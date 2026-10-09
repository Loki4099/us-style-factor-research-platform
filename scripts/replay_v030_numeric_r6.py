"""Developer regression: replay existing raw objects through the new single cleaner."""
import json
from pathlib import Path
from uuid import UUID
from datetime import date
import pandas as pd
from sqlalchemy import create_engine,text
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.data.ready_market import read_ready
from style_rotation.data.security_history import SecurityHistoryReference
from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.refresh.cn_sina import clean_akshare_sina_payload
from style_rotation.data.refresh.cleaning import clean_yahoo_chart_payload,build_total_return_panel
from style_rotation.data.asset_adoption import market_coordinates_equal
from style_rotation.data.market_correction import reconcile_volume_revision
cfg=json.loads(Path("deployment/v030-runtime.json").read_bytes())
e=create_engine(cfg["database_url"],hide_parameters=True,connect_args={"options":"-c default_transaction_read_only=on"})
s=UnifiedAssetData(e,Path(cfg["output_root"])/"asset-data",historical_assembly=True);lake=DockerVolumeBlobStore()
audit=json.loads(Path("reports/v0.30/p1/numeric-r6/audit.json").read_bytes());results=[]
wanted={"004f0539-e292-501c-a9c4-4701348bfd9e","90400b8f-ccfe-5491-9cb4-a941bf132650","c6869fe7-d1ad-58bd-b2da-542cefe090d0","00df887c-c8e9-528b-bd1e-faf63f681a87","33f2ad61-d764-55b4-adc7-947398224ba3","9a49e54c-7822-50f4-ae37-9c35abfcc3bb"}
for a in audit["assets"]:
 if a["listing"] not in wanted:continue
 wanted.remove(a["listing"])
 try:
    with e.connect() as c:
      raw=c.execute(text("SELECT s.* FROM data.source_snapshot s JOIN data.source_snapshot_blob b ON b.snapshot_id=s.snapshot_id WHERE s.subject_key=:id AND s.request_parameters->>'start'<='2021-09-10' ORDER BY s.fetched_at DESC LIMIT 1"),dict(id=a["listing"])).mappings().one()
    ref=s.reference(UUID(a["listing"]),"market_daily_bar",revision_id=UUID(a["old_revision"]))
    old=read_ready(s,SecurityHistoryReference(ref.security_sid,date.max,ref.knowledge_cutoff_at,(ref,),()))
    payload=lake.read(raw["content_hash"]);kw=dict(symbol=raw["request_parameters"]["provider_symbol"],listing_sid=a["listing"],security_sid=str(ref.security_sid),as_of_at=raw["as_of_at"])
    if a["lane"].startswith("cn_"):fresh=clean_akshare_sina_payload(payload,**kw,end_exclusive=date.fromisoformat(raw["request_parameters"]["end_exclusive"]))
    else:fresh=clean_yahoo_chart_payload(payload,**kw,exclude_incomplete_observations=True,exclude_invalid_observations=True,coordinate_required_start=date(2021,9,10))
    fresh=fresh.reset_index()
    for x in (old,fresh):x["session_date"]=pd.to_datetime(x.session_date)
    fresh=fresh.loc[fresh.session_date.ge(old.session_date.min())]
    complete=set(old.session_date)<=set(fresh.session_date)
    overlap=old.loc[old.session_date.isin(fresh.session_date)]
    recent=fresh.loc[fresh.session_date.isin(old.session_date)]
    from style_rotation.data.market_numeric import VOLUME_FIELDS
    comparable=market_coordinates_equal(overlap.drop(columns=list(VOLUME_FIELDS),errors="ignore"),recent.drop(columns=list(VOLUME_FIELDS),errors="ignore"))
    corrected=None if complete else reconcile_volume_revision(old,fresh)
    results.append(dict(asset=a["security_key"],snapshot=str(raw["snapshot_id"]),source_hash=raw["content_hash"],rows=len(fresh),price_action_overlap_equal=comparable,status="complete_source" if complete else "volume_revision" if corrected is not None else "equal_overlap",new_end=str(fresh.session_date.max()),old_end=str(old.session_date.max())))
 except Exception as ex:results.append(dict(asset=a["security_key"],status="error",error=type(ex).__name__+":"+str(ex)[:180]))
Path("reports/v0.30/p1/numeric-r6/raw-cleaner-replay.json").write_text(json.dumps(results,indent=2),encoding="utf8")
print(json.dumps(results),flush=True);e.dispose()
