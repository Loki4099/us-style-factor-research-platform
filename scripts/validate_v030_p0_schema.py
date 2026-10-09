"""Validate P0 proposed DDL in the isolated restored database, always rollback."""
import json,re,hashlib
from pathlib import Path
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url
ROOT=Path(__file__).resolve().parents[1]
R=ROOT/'reports/v0.30/p0-20260929'
def main():
 cfg=json.loads((ROOT/'deployment/active-runtime.json').read_bytes())
 recovery=json.loads((R/'backup-restore-check.json').read_bytes())
 target=recovery['restore_database']
 assert target.startswith('style_rotation_p0_restore_')
 sql=(ROOT/'docs/v0.30/P0_MINIMAL_SCHEMA.sql').read_text(encoding='utf-8-sig')
 names=re.findall(r'CREATE TABLE (\w+\.\w+)',sql)
 engine=create_engine(make_url(cfg['database_url']).set(database=target))
 checks=[]
 with engine.connect() as c:
  assert c.scalar(text('SELECT current_database()'))==target
  assert all(c.scalar(text('SELECT to_regclass(:n)'),{'n':n}) is None for n in names)
  c.exec_driver_sql(sql)
  assert all(c.scalar(text('SELECT to_regclass(:n)'),{'n':n}) for n in names)
  checks.append('all 10 tables and foreign keys created on restored v0.26')
  def rejected(statement,params,expected):
   sp=c.begin_nested()
   try:c.execute(text(statement),params)
   except Exception as e:
    sp.rollback()
    assert getattr(e.orig,'sqlstate',None)==expected,(type(e).__name__,getattr(e.orig,'sqlstate',None))
    return
   sp.rollback();raise AssertionError('invalid operation accepted')
  insert="INSERT INTO data.raw_blob VALUES (:h,:p,12,'application/json',now())"
  for i,p in enumerate(['../escape','C:/escape','/escape','a/../escape','a\\..\\escape']):
   rejected(insert,{'h':format(i,'064x'),'p':p},'23514')
  checks.append('absolute and traversal paths rejected')
  c.execute(text(insert),{'h':'a'*64,'p':'raw/sha256/aa/object.json'})
  rejected(insert,{'h':'a'*64,'p':'raw/other.json'},'23505')
  rejected("UPDATE data.raw_blob SET byte_count=13",{},'P0001')
  rejected("DELETE FROM data.raw_blob",{},'P0001')
  checks.extend(['content hash deduplication enforced','raw evidence update and delete rejected'])
  c.rollback()
  assert all(c.scalar(text('SELECT to_regclass(:n)'),{'n':n}) is None for n in names)
  checks.append('transaction rollback removed all draft schema objects')
 with create_engine(cfg['database_url']).connect() as live:
  live.execute(text('SET TRANSACTION READ ONLY'))
  assert all(live.scalar(text('SELECT to_regclass(:n)'),{'n':n}) is None for n in names)
  checks.append('active database has no draft tables')
 result={'status':'passed','database':target,'ddl_sha256':hashlib.sha256(sql.encode()).hexdigest(),'tables':names,'checks':checks,'limits':['Does not certify worker leases, publication atomicity, price semantics or full constraint behavior; P1 integration tests remain required.']}
 (R/'schema-validation.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
 print(json.dumps(result))
if __name__=='__main__':main()
