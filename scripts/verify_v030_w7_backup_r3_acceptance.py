"""W7 candidate-only backup and head manifest before normal-client validation."""
import hashlib,json,subprocess,zipfile
from pathlib import Path
from datetime import datetime,UTC
from sqlalchemy import create_engine,text
root=Path(__file__).resolve().parents[1]
cfg=json.loads((root/'deployment/v030-runtime.json').read_bytes())
e=create_engine(cfg['database_url'],hide_parameters=True)
assert e.url.database=='style_rotation_v030_candidate'
out=Path('C:/ProgramData/MigratoryBird/v030/backups/r3-20261005');out.mkdir(parents=True,exist_ok=True)
report={'at':datetime.now(UTC).isoformat(),'root':str(out),'restore_performed':False}
with e.connect() as c:
 c.execute(text('SET TRANSACTION READ ONLY'))
 tables=['data.asset_dimension_head','data.asset_status_head','data.universe_membership_head','data.asset_pool_head','product.recommendation_head']
 report['heads']={t:sorted([dict(r) for r in c.execute(text('SELECT * FROM '+t)).mappings()],key=lambda r:json.dumps(r,sort_keys=True,default=str)) for t in tables}
 report['counts']={t:c.scalar(text('SELECT count(*) FROM '+t)) for t in ['data.dataset_revision','product.rolling_backtest','ops.product_run','ops.pipeline_task']}
p=out/'candidate.dump'
assert not p.exists(),'preserve existing backup'
with p.open('wb') as f:
 subprocess.run(['docker','exec','migratorybird-v025-p1-postgres','pg_dump','-U',e.url.username,'-d',e.url.database,'-Fc'],stdout=f,stderr=subprocess.PIPE,check=True,timeout=180)
with p.open('rb') as f:
 r=subprocess.run(['docker','exec','-i','migratorybird-v025-p1-postgres','pg_restore','--list'],stdin=f,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=90)
(out/'dump-toc.txt').write_bytes(r.stdout)
report['dump']={'bytes':p.stat().st_size,'sha256':hashlib.file_digest(p.open('rb'),'sha256').hexdigest(),'toc_readable':True}
freeze=json.loads((root/'reports/v0.30/p1/round3/freeze.json').read_bytes())
# Include only code/config/test inputs recorded by the freeze; never copy runtime data.
files=freeze.get('files',{})
with zipfile.ZipFile(out/'source-config.zip','w',zipfile.ZIP_DEFLATED) as z:
 for name in files:
  path=root/name
  if path.is_file():z.write(path,name)
report['source_zip_files']=len(zipfile.ZipFile(out/'source-config.zip').namelist())
(root/'reports/v0.30/p1/round3-acceptance/pre-client-backup.json').write_text(json.dumps(report,indent=2,default=str),encoding='utf8')
print(json.dumps({k:v for k,v in report.items() if k not in {'heads'}}))
