"""Read-only checks of published current product summaries, not all-trade equivalence."""
import json,math,time
import os
from pathlib import Path
from datetime import datetime,UTC
import httpx
out=Path(os.environ.get('MIGRATORYBIRD_VALIDATION_DIR', 'reports/v0.30/p1/fifth5'))
rows=[]
with httpx.Client(base_url='http://127.0.0.1:8000',timeout=180) as client:
 freshness=client.get('/api/v2/data-freshness');freshness.raise_for_status();freshness=freshness.json()
 for product in freshness['products']:
  key=product['product_key'];entry=dict(product=key,errors=[])
  try:
   d=client.get('/api/v2/current/products/'+key);d.raise_for_status();d=d.json()
   r=client.get('/api/v2/products/'+key+'/rolling-backtest');r.raise_for_status();r=r.json()
   rec=d['current_recommendation'];entry.update(decision_session=rec['decision_session'],coverage_start=r['coverage_start'],coverage_end=r['coverage_end'],recommendation_current=product['recommendation_current'],inputs_current=r['inputs_current'],market_current=r['market_current'])
   assert product['recommendation_current'] and r['inputs_current'] and r['market_current'],'not_current'
   weights=[float(m['target_weight']) for m in rec['members']]
   assert all(math.isfinite(w) and w>=-1e-9 for w in weights),'invalid_recommendation_weight'
   assert abs(sum(weights)-1)<1e-7,'recommendation_weights_do_not_sum_to_one'
   for path in r['paths']:
    v=path['latest_valuation'];holdings=[float(h['close_weight']) for h in path['latest_holdings']]
    assert all(math.isfinite(w) and w>=-1e-9 for w in holdings),'invalid_holding'
    assert abs(sum(holdings)+float(v['reserve_weight'])-1)<1e-6,'holdings_cash_do_not_sum_to_one'
    assert v['session_date'][:10]==r['coverage_end'],'valuation_not_current'
    assert float(path['series'][0]['net_nav'])==1,'initial_nav'
    assert all(math.isfinite(float(s['net_nav'])) and float(s['net_nav'])>0 for s in path['series']),'invalid_nav'
   entry['paths']=len(r['paths'])
  except Exception as error:entry['errors'].append(type(error).__name__+':'+str(error)[:250])
  rows.append(entry)
  print(key,entry['errors'] or 'passed',flush=True)
report=dict(at=datetime.now(UTC).isoformat(),passed=len(rows)==15 and all(not r['errors'] for r in rows),summary_checks_only=True,products=rows)
(out/'product-results.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
raise SystemExit(0 if report['passed'] else 1)
