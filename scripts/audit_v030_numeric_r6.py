"""Read-only complete current-lane overlap audit; pins both source and asset heads."""
import json
from uuid import UUID
from datetime import date, datetime, UTC
from pathlib import Path
import numpy as np
import pandas as pd
from sqlalchemy import create_engine, text
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.data.security_history import SecurityHistoryReference
from style_rotation.data.ready_market import read_ready
from style_rotation.data.asset_adoption import market_coordinates_equal

out=Path('reports/v0.30/p1/numeric-r6'); out.mkdir(parents=True,exist_ok=True)
cfg=json.loads(Path('deployment/v030-runtime.json').read_bytes())
e=create_engine(cfg['database_url'],hide_parameters=True,connect_args={'connect_timeout':10,'options':'-c default_transaction_read_only=on'})
root=Path(cfg['output_root'])/'asset-data'; service=UnifiedAssetData(e,root,historical_assembly=True);pools=AssetPoolService(e)
report={'started_at':datetime.now(UTC).isoformat(),'read_only':True,'assets':[],'lanes':[]}
numeric=['open_as_traded','high_as_traded','low_as_traded','close_as_traded','volume','volume_as_traded','volume_provider_split_normalized','cash_dividend','capital_gain_distribution','split_ratio']
def save(): (out/'audit.json').write_text(json.dumps(report,indent=2,default=str),encoding='utf-8')
for lane,definition in PRODUCTION_LANES.items():
 pool=pools.resolve(profile='production_current',activation_channel=definition.activation_channel);binding=pool.binding('valuation_market')
 fresh=service.reader.read(dataset_revision_id=binding.dataset_revision_id,revision_fingerprint=binding.revision_fingerprint,data_root=root).frame
 with e.connect() as c:
  heads={str(r.listing_sid):r.dataset_revision_id for r in c.execute(text("SELECT listing_sid,dataset_revision_id FROM data.asset_dimension_head WHERE dimension_key='market_daily_bar'"))}
  names={str(r.security_sid):r.security_key for r in c.execute(text('SELECT security_sid,security_key FROM catalog.security'))}
 report['lanes'].append(dict(lane=lane,source_revision=str(binding.dataset_revision_id),coverage_end=str(binding.coverage_end),subjects=int(fresh.listing_sid.nunique())))
 for listing,g in fresh.groupby('listing_sid',sort=True):
  row=dict(lane=lane,listing=str(listing),fresh_revision=str(binding.dataset_revision_id),old_revision=str(heads.get(str(listing))))
  try:
   if str(listing) not in heads:
    row['status']='no_previous_head';continue
   ref=service.reference(UUID(str(listing)),'market_daily_bar',revision_id=heads[str(listing)]);row['security_key']=names[str(ref.security_sid)]
   old=read_ready(service,SecurityHistoryReference(ref.security_sid,date.max,ref.knowledge_cutoff_at,(ref,),()))
   a=old.copy();b=g.copy()
   for f in [a,b]:f['session_date']=pd.to_datetime(f.session_date)
   row.update(old_rows=len(a),new_rows=len(b),old_end=str(a.session_date.max()),new_end=str(b.session_date.max()))
   a=a.set_index('session_date');b=b.set_index('session_date');days=a.index.intersection(b.index);a=a.loc[days].sort_index();b=b.loc[days].sort_index()
   row['overlap']=len(days);row['r5_equal']=market_coordinates_equal(a.reset_index(),b.reset_index());row['numeric']={}
   for key in numeric:
    if key not in a and key not in b:continue
    if key not in a or key not in b:row['numeric'][key]={'schema_missing':True};continue
    x=a[key].to_numpy(dtype=float);y=b[key].to_numpy(dtype=float);finite=np.isfinite(x)&np.isfinite(y);diff=np.abs(x[finite]-y[finite]);bad=~((x==y)|(np.isnan(x)&np.isnan(y)))
    if not bad.any():continue
    # Audit candidate bounds only: small serialized-decimal floor plus 64 floating ULPs.
    scale=np.maximum(np.abs(x[finite]),np.abs(y[finite]));bound=5.1e-11+64*np.spacing(scale)
    item=dict(differing=int(bad.sum()),max_absolute=float(diff.max()) if len(diff) else None,max_relative=float((diff/np.maximum(scale,1e-300)).max()) if len(diff) else None,outside_decimal_ulp_bound=int((diff>bound).sum()),null_or_nonfinite_mismatch=int((bad&~finite).sum()))
    ids=np.flatnonzero(bad)[:2];item['examples']=[dict(day=str(a.index[i]),old=float(x[i]),new=float(y[i])) for i in ids]
    row['numeric'][key]=item
   adjusted=[f'{k}_adj' for k in ['open','high','low','close']]
   if len(a) and set(adjusted)<=set(a)&set(b):
    x=a[adjusted].to_numpy(dtype=float);y=b[adjusted].to_numpy(dtype=float);scale=x[-1,3]/y[-1,3]
    row['adjusted_max_relative_after_scale']=float(np.max(np.abs(x-y*scale)/np.maximum(np.abs(x),1e-300)))
   row['status']='compared'
  except Exception as ex:row.update(status='error',error=type(ex).__name__+':'+str(ex)[:200])
  finally:report['assets'].append(row)
  if len(report['assets'])%50==0:save();print(lane,len(report['assets']),flush=True)
 save();print('lane_done',lane,flush=True)
report['finished_at']=datetime.now(UTC).isoformat();save();print('done',len(report['assets']),flush=True);e.dispose()
