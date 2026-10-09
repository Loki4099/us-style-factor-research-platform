"""P0 only: consistent v0.26 backup and isolated restore; never changes active pointers."""
import hashlib,json,os,shutil,subprocess
from datetime import datetime,timezone
from pathlib import Path
from sqlalchemy import create_engine,text
ROOT=Path(__file__).resolve().parents[1]
REPORT=ROOT/'reports/v0.30/p0-20260929'
CFG=json.loads((ROOT/'deployment/active-runtime.json').read_bytes())
STAMP=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
BACKUP=Path(os.environ['LOCALAPPDATA'])/'MigratoryBird/backups'/f'v026-p0-v030-{STAMP}'
RESTORE=f'style_rotation_p0_restore_{STAMP.lower()}'
CONTAINER='migratorybird-v025-p1-postgres'
USER='style_rotation'

def digest(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def run(args,**kw):return subprocess.run(args,check=True,**kw)
def snapshots(c):
 tables=c.execute(text("SELECT table_schema,table_name FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog','information_schema') AND table_type='BASE TABLE' ORDER BY 1,2")).all()
 result={}
 for schema,table in tables:
  ident='"'+schema.replace('"','""')+'"."'+table.replace('"','""')+'"'
  hashes=sorted(hashlib.sha256(json.dumps(row,sort_keys=True,separators=(',',':')).encode()).hexdigest() for row in c.execute(text(f'SELECT row_to_json(t) FROM {ident} t')).scalars())
  result[f'{schema}.{table}']={'rows':len(hashes),'sha256':hashlib.sha256('\n'.join(hashes).encode()).hexdigest()}
 return result

def main():
 BACKUP.mkdir(parents=True,exist_ok=False)
 engine=create_engine(CFG['database_url'])
 dump=BACKUP/'database.dump'
 with engine.connect() as c:
  c.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
  snapshot=c.scalar(text('SELECT pg_export_snapshot()'))
  with dump.open('wb') as f:
   run(['docker','exec',CONTAINER,'pg_dump','-U',USER,'-d','style_rotation_v026_s6','-Fc','--snapshot='+snapshot],stdout=f)
  print('database snapshot exported; calculating table fingerprints',flush=True)
  before=snapshots(c)
  evidence=[dict(x) for x in c.execute(text('SELECT manifest_uri,manifest_hash FROM product.research_evidence')).mappings()]
  partitions=[dict(x) for x in c.execute(text('SELECT object_uri,payload_hash FROM product.research_evidence_partition')).mappings()]
  c.rollback()
 source=Path(CFG['output_root']).resolve()
 target=BACKUP/'file-snapshot'
 target.mkdir()
 manifest=[]
 for idx,p in enumerate(sorted(source.rglob('*'))):
  if not p.is_file():continue
  if p.is_symlink():raise ValueError('unexpected symlink in runtime data')
  relative=p.relative_to(source)
  q=target/relative;q.parent.mkdir(parents=True,exist_ok=True)
  original=digest(p);shutil.copy2(p,q)
  if digest(q)!=original or digest(p)!=original:raise ValueError('file changed or copy differs: '+str(relative))
  manifest.append({'path':relative.as_posix(),'bytes':q.stat().st_size,'sha256':original})
  if len(manifest)%2000==0:print('verified copied files',len(manifest),flush=True)
 # Verify every product evidence file through the restored root, including logical row count readability.
 import pyarrow.parquet as pq
 for row in evidence:
  p=target/'product-evidence'/row['manifest_uri']
  if digest(p)!=row['manifest_hash']:raise ValueError('evidence manifest mismatch')
  json.loads(p.read_bytes())
 for row in partitions:
  p=target/'product-evidence'/row['object_uri']
  if digest(p)!=row['payload_hash']:raise ValueError('evidence partition mismatch')
  pq.read_metadata(p)
 (BACKUP/'file-manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
 # Capture tracked and untracked maintained source; dependencies and runtime data excluded by explicit roots.
 from zipfile import ZipFile,ZIP_DEFLATED
 with ZipFile(BACKUP/'source-snapshot.zip','x',ZIP_DEFLATED) as z:
  roots=['src','scripts','migrations','v0.24','v0.25','v0.26','docs','frontend/src','frontend/public']
  paths=[]
  for name in roots:
   folder=ROOT/name
   if folder.exists():paths.extend(p for p in folder.rglob('*') if p.is_file() and not any(x in p.parts for x in ('__pycache__','node_modules','.git','.pytest_cache')))
  paths.extend(ROOT/n for n in ['README.md','pyproject.toml','requirements.lock','alembic.ini','compose.yaml','deployment/active-runtime.json','frontend/package.json','frontend/pnpm-lock.yaml'] if (ROOT/n).exists())
  for p in paths:z.write(p,p.relative_to(ROOT).as_posix())
 run(['git','bundle','create',str(BACKUP/'source.bundle'),'--all'],cwd=ROOT,capture_output=True)
 shutil.copy2(ROOT/'deployment/active-runtime.json',BACKUP/'active-runtime.json')
 shutil.copy2(ROOT/'src/style_rotation/config/current_release.json',BACKUP/'current-release.json')
 run(['docker','exec',CONTAINER,'createdb','-U',USER,RESTORE],capture_output=True)
 with dump.open('rb') as f:run(['docker','exec','-i',CONTAINER,'pg_restore','-U',USER,'-d',RESTORE,'--exit-on-error'],stdin=f,capture_output=True)
 recovered_engine=create_engine(CFG['database_url'].rsplit('/',1)[0]+'/'+RESTORE)
 with recovered_engine.connect() as c:
  c.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
  after=snapshots(c)
  c.rollback()
 if before!=after:raise ValueError('restored database fingerprint differs')
 recovered_engine.dispose();engine.dispose()
 result={'status':'passed','created_at':datetime.now(timezone.utc).isoformat(),'backup_root':str(BACKUP),'restore_database':RESTORE,'production_unchanged':True,'tables':before,'table_count':len(before),'rows':sum(x['rows'] for x in before.values()),'file_count':len(manifest),'file_bytes':sum(x['bytes'] for x in manifest),'evidence_manifests_verified':len(evidence),'evidence_partitions_readable':len(partitions),'database_dump_sha256':digest(dump),'source_zip_sha256':digest(BACKUP/'source-snapshot.zip'),'git_head':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),'off_device_backup':False,'limits':['No restored API was started; database and evidence readers verified independently.','File copy is verified per-file; no global filesystem snapshot or concurrent writer pause. Immutable evidence is fully checked.','Source snapshot generated during P0; final planning artifacts live in repository reports separately.']}
 (REPORT/'backup-restore-check.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
 (BACKUP/'RECOVERY-INDEX.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
 print(json.dumps({k:v for k,v in result.items() if k!='tables'}),flush=True)
if __name__=='__main__':main()
