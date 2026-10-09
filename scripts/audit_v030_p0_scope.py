"""Read-only P0 asset/contract/dependency inventory for incremental v0.30 design."""
import json,hashlib,sys
from datetime import datetime,timezone,timedelta
from pathlib import Path
from sqlalchemy import create_engine,text
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.data.refresh.contracts import load_daily_refresh_policy
from refresh_v024_production_asset_pool import _target_calendar
R=ROOT/'reports/v0.30/p0-20260929'
def write(name,obj):(R/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str)+'\n',encoding='utf-8')
def rows(c,q,p=None):return [dict(r) for r in c.execute(text(q),p or {}).mappings()]
def main():
 now=datetime.now(timezone.utc)
 cfg=json.loads((ROOT/'deployment/active-runtime.json').read_bytes())
 factors=json.loads((ROOT/'v0.26/contracts/registries/factors.v0.26.0.json').read_bytes())
 methods=json.loads((ROOT/'v0.26/contracts/registries/research_methods.v0.26.0.json').read_bytes())
 entries={x['factor_id']:x for x in factors['catalog']['entries']}
 definitions={x['definition_id']:x for x in factors['definitions']}
 binding={x['input_key']:x for x in factors['input_contract']['input_bindings']}
 derived={x['derived_key']:x for x in factors['input_contract']['derived_inputs']}
 def fields(node):
  result=set()
  if node.get('op')=='Field':result.add(node['params']['field_key'])
  for arg in node.get('args',[]):result.update(fields(arg))
  return result
 def factor(factor_id):
  entry=entries[factor_id];d=definitions[entry['formula_definition_id']]
  keys=fields(d['raw_expression'])
  pending=list(keys)
  while pending:
   k=pending.pop()
   if k in derived:
    for f in fields(derived[k]['expression']):
     if f not in keys:keys.add(f);pending.append(f)
  return {'factor_id':factor_id,'formula_definition_id':d['definition_id'],'name':entry['name'],'scope':entry['scope'],'native_universe_key':entry['native_universe_key'],'output':entry['output'],'history':d['history'],'known_at':d['known_at'],'inputs':entry['inputs'],'formula_fields':sorted(keys),'formula_bindings':[binding[k] for k in sorted(keys) if k in binding]}
 engine=create_engine(cfg['database_url'])
 with engine.connect() as c:
  c.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
  heads=rows(c,"SELECT h.*,p.universe_definition_id,p.membership_revision_id,p.data_binding_set_id,p.coverage_start,p.coverage_end,u.universe_key,u.membership_mode FROM data.asset_pool_head h JOIN data.asset_pool_release p USING(asset_pool_revision_id) JOIN catalog.universe_definition u USING(universe_definition_id) ORDER BY activation_channel")
  for h in heads:
   h['bindings']=rows(c,"SELECT b.dataset_role,b.dataset_key,b.requirement_level,b.dataset_revision_id,r.coverage_start,r.coverage_end,r.revision_fingerprint FROM data.asset_pool_data_binding b JOIN data.dataset_revision r USING(dataset_revision_id) WHERE b.data_binding_set_id=:id ORDER BY b.dataset_role",{'id':h['data_binding_set_id']})
   h['member_intervals']=rows(c,"SELECT m.security_sid,s.security_key,s.name,s.instrument_family,m.effective_from,m.effective_to,m.known_at,m.knowledge_class FROM data.universe_membership_interval m JOIN catalog.security s USING(security_sid) WHERE m.membership_revision_id=:id ORDER BY s.security_key,m.effective_from",{'id':h['membership_revision_id']})
   h['distinct_historical_members']=len({x['security_sid'] for x in h['member_intervals']})
   if h['usage_profile']=='production_current':
    h['eligibility']=rows(c,"SELECT e.security_sid,s.security_key,e.listing_sid,e.is_current_member,e.is_quotable,e.is_tradable,e.freshness_state,e.reason_codes FROM data.production_eligibility_snapshot e JOIN catalog.security s USING(security_sid) WHERE e.asset_pool_revision_id=:id ORDER BY s.security_key",{'id':h['asset_pool_revision_id']})
    h['current_members']=sum(x['is_current_member'] for x in h['eligibility'])
    h['quotable_members']=sum(x['is_quotable'] for x in h['eligibility'])
  products=rows(c,"SELECT d.product_key,d.display_name,v.product_version_id,v.contract_release_sha256,v.production_activation_channel,v.resolved_configuration,e.coverage_start,e.coverage_end FROM product.product_definition d JOIN product.deployment p USING(product_definition_id) JOIN product.product_version v ON v.product_version_id=p.deployed_product_version_id JOIN product.research_evidence e USING(product_version_id) WHERE p.lifecycle_state='active' ORDER BY d.product_key")
  used=set(); product_scope=[]
  for p in products:
   config=p.pop('resolved_configuration');sel=config['framework_selection']
   p['selection']=sel
   ids=sorted({f['factor_id'] for b in sel['branches'] for f in b['signals']['factors']})
   used.update(ids);p['selected_factor_ids']=ids
   p['resolved_research_windows']=[{'activation_channel':ctx.get('activation_channel'),'universe_key':ctx.get('universe_key'),'resolved_window':ctx.get('resolved_window')} for ctx in config.get('input_contexts',[])]
   p['models']=[b['signals']['model'] for b in sel['branches']]
   p['timing_reference_rules']=[b['rule'] for b in sel['branches'] if 'rule' in b]
   p['factors']=[factor(fid) for fid in ids]
   p['required_fixed_subjects']=sorted({i['subject_key'] for f in p['factors'] for i in f['inputs'] if i.get('subject_key')})
   p['latest_recommendation']=rows(c,"SELECT decision_session,effective_session,published_at FROM product.recommendation WHERE product_version_id=:id ORDER BY decision_session DESC,published_at DESC LIMIT 1",{'id':p['product_version_id']})
   product_scope.append(p)
  securities=rows(c,'SELECT * FROM catalog.security ORDER BY security_key')
  listings=rows(c,'SELECT * FROM catalog.listing ORDER BY security_sid,valid_from')
  identifiers=rows(c,"SELECT * FROM catalog.identifier_interval WHERE provider_key IN ('yahoo_yfinance','akshare_sina','cboe','fred') ORDER BY security_sid,provider_key,valid_from")
  source_providers=rows(c,"SELECT response_metadata->>'adapter' AS adapter,count(*) AS snapshots,min(fetched_at) AS first_fetched,max(fetched_at) AS last_fetched FROM data.source_snapshot GROUP BY 1 ORDER BY 1")
  baseline=rows(c,'SELECT * FROM ops.database_baseline ORDER BY activated_at')
  db=rows(c,'SELECT version() AS server_version,current_database() AS database,pg_database_size(current_database()) AS bytes')
  c.rollback()
 targets={}
 for market in ['CN','US']:
  target,cal=_target_calendar(now,None,market_key=market)
  targets[market]={'expected_session':str(target),'policy':load_daily_refresh_policy(market).model_dump(mode='json')}
 lanes=[]
 for key,lane in PRODUCTION_LANES.items():
  p=next(x for x in heads if x['activation_channel']==lane.activation_channel)
  h=next(x for x in heads if x['activation_channel']==lane.research_source_channel)
  lanes.append({'lane':key,'market':lane.market_key,'production_channel':lane.activation_channel,'research_channel':lane.research_source_channel,'expected_session':targets[lane.market_key]['expected_session'],'production_end':p['coverage_end'],'research_start':h['coverage_start'],'research_end':h['coverage_end'],'first_unchecked_calendar_date':str(p['coverage_end']+timedelta(days=1)),'note':'Actual first missing trading session is calendar-derived; do not request weekends as missing bars.','current_member_count':p['current_members'],'quotable_count':p['quotable_members'],'distinct_research_members':h['distinct_historical_members'],'bindings':p['bindings']})
 result={'schema':'migratorybird.v030.p0.scope.v1','as_of':now.isoformat(),'base_version':'0.26.0','target_version':'0.30.0','database':db,'database_baseline':baseline,'targets':targets,'lanes':lanes,'heads':heads,'securities':securities,'listings':listings,'identifiers':identifiers,'active_products':product_scope,'used_factors':[factor(fid) for fid in sorted(used)],'all_selectable_factor_inputs':[{'factor_id':x['factor_id'],'inputs':x['inputs'],'native_universe_key':x['native_universe_key']} for x in entries.values() if x['visibility']=='selectable'],'input_bindings':factors['input_contract']['input_bindings'],'training_presets':methods['training_presets'],'targets_contract':methods['targets'],'execution_environments':methods['market_execution_environments'],'source_snapshot_providers':source_providers,'limits':['Catalog identities include historical securities, not an authorization to collect every catalog entry.','Research windows are pinned historical evidence, not current deploy-time warmup calculations.','Factor history, model training/validation/target maturity and timing reference history are separate constraints; no single fixed warmup is inferred.']}
 write('scope-and-dependencies.json',result)
 print(json.dumps({'lanes':[{k:str(v) for k,v in l.items() if k not in ('bindings','note')} for l in lanes],'active_products':len(products),'used_factors':len(used),'fixed_subjects':sorted({x for p in product_scope for x in p['required_fixed_subjects']}),'factor_history':{fid:factor(fid)['history'] for fid in sorted(used)}},ensure_ascii=False),flush=True)
 engine.dispose()
if __name__=='__main__':main()
