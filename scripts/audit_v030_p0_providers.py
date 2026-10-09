"""Bounded provider probes; archive evidence only, no production publication."""
import hashlib,io,json,os,sys
from datetime import datetime,timezone,date,timedelta
from pathlib import Path
from urllib.request import Request,urlopen
import pandas as pd
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from refresh_v024_production_asset_pool import _target_calendar
from style_rotation.data.refresh.cn_sina import AkshareSinaDailySeriesProvider,clean_akshare_sina_payload
from style_rotation.data.etf.acquisition import DirectYahooChartAdapter
from style_rotation.data.refresh.cleaning import clean_yahoo_chart_payload
from style_rotation.data.refresh.planning import ProviderFetchRequest
from style_rotation.data.providers.cboe import CboeVixDailyProvider
from style_rotation.data.rates import parse_fred_rate_payload
from style_rotation.data.current_membership import fetch_public_evidence,parse_current_sp500_evidence,STATE_STREET_SPY_HOLDINGS_URL,NASDAQ_LISTED_URL,OTHER_LISTED_URL
R=ROOT/'reports/v0.30/p0-20260929'
now=datetime.now(timezone.utc)
RAW=Path(os.environ['LOCALAPPDATA'])/'MigratoryBird/evidence'/('v030-p0-probes-'+now.strftime('%Y%m%dT%H%M%SZ'))
RAW.mkdir(parents=True,exist_ok=False)
results=[]
def save(key,payload):
 digest=hashlib.sha256(payload).hexdigest();p=RAW/(key+'-'+digest+'.raw');p.write_bytes(payload)
 return {'raw_path':str(p),'sha256':digest,'bytes':len(payload)}
def task(key,fn):
 try:
  r=fn();r.update(key=key,status='passed');results.append(r)
 except Exception as e:results.append({'key':key,'status':'failed','error_type':type(e).__name__,'error':str(e)[:800]})
 (R/'provider-probes.json').write_text(json.dumps({'checked_at':now.isoformat(),'status':'passed' if all(r['status']=='passed' for r in results) else 'partial','evidence_only':True,'results':results},indent=2,default=str),encoding='utf-8')
 print(json.dumps(results[-1],default=str),flush=True)

def market(symbol,market):
 target,_=_target_calendar(now,None,market_key=market)
 req=ProviderFetchRequest(subject_key=symbol,provider_symbol=symbol,start=target-timedelta(days=40),end_exclusive=target+timedelta(days=1),request_fingerprint=hashlib.sha256((symbol+str(target)).encode()).hexdigest())
 if market=='CN':
  raw=AkshareSinaDailySeriesProvider(timeout_seconds=20).fetch(req)
  frame=clean_akshare_sina_payload(raw.payload,symbol=symbol,listing_sid='probe-listing',security_sid='probe-security',as_of_at=raw.as_of_at,end_exclusive=req.end_exclusive)
  action_info={'representation':'exact history and hfq bytes within captured envelope; source returns full history'}
 else:
  raw=DirectYahooChartAdapter(timeout_seconds=20).fetch(symbol,req.start,req.end_exclusive)
  frame=clean_yahoo_chart_payload(raw.payload,symbol=symbol,listing_sid='probe-listing',security_sid='probe-security',as_of_at=raw.fetched_at)
  action_info={'actions_returned':raw.actions,'representation':'exact chart JSON with events; empty recent actions does not prove historical action completeness'}
 evidence=save(symbol,raw.payload)
 days=pd.to_datetime(frame.reset_index()['session_date'])
 latest=days.max().date()
 if latest<target:raise ValueError(f'source stale: latest={latest},expected={target},archived={evidence["raw_path"]}')
 return {**evidence,'expected_session':str(target),'latest_session':str(latest),'rows':len(frame),'columns':list(frame.columns),'actions':action_info}

def vix():
 req=ProviderFetchRequest(subject_key='vix',provider_symbol='VIX',start=date(2007,1,1),end_exclusive=now.date()+timedelta(days=1),request_fingerprint='0'*64)
 raw=CboeVixDailyProvider().fetch(req);f=pd.read_csv(io.BytesIO(raw.payload));dt=pd.to_datetime(f['DATE'])
 target,_=_target_calendar(now,None,market_key='US')
 if dt.max().date()<target:raise ValueError('VIX latest session behind expected')
 return {**save('VIX',raw.payload),'rows':len(f),'latest_date':str(dt.max().date()),'expected_session':str(target)}
def fred():
 url='https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS3MO&cosd=2026-09-01&coed='+str(now.date())
 with urlopen(Request(url,headers={'User-Agent':'MigratoryBird-P0/0.30'}),timeout=30) as r:payload=r.read()
 f=parse_fred_rate_payload(payload,series_key='dgs3mo_daily',provider_series_id='DGS3MO')
 return {**save('DGS3MO',payload),'rows':len(f),'columns':list(f.columns),'last_rows':f.reset_index().tail(2).to_dict('records'),'note':'Economic reference publication cadence differs from exchange close; no same-day freshness asserted.'}
def membership():
 data=[];evidence=[]
 for key,url in [('state_street_spy',STATE_STREET_SPY_HOLDINGS_URL),('nasdaq_trader',NASDAQ_LISTED_URL),('nasdaq_trader_other',OTHER_LISTED_URL)]:
  raw=fetch_public_evidence(provider_key='nasdaq_trader' if key.startswith('nasdaq') else key,url=url,series_key=key,user_agent='MigratoryBird P0 research')
  data.append(raw);evidence.append(save(key,raw.payload))
 target,_=_target_calendar(now,None,market_key='US')
 parsed=parse_current_sp500_evidence(*(r.payload for r in data),target_session=target,knowledge_cutoff_at=max(r.fetched_at for r in data))
 return {'objects':evidence,'parsed_type':type(parsed).__name__,'evidence_summary':str(parsed)[:600],'note':'Current membership proxy only; does not validate historical constituents.'}
for symbol,market_key in [('SPY','US'),('AAPL','US'),('SH510300','CN'),('SZ159909','CN')]:task(symbol,lambda s=symbol,m=market_key:market(s,m))
task('VIX',vix);task('DGS3MO',fred);task('current_membership',membership)
