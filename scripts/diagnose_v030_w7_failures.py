"""Read-only/state-rollback diagnostics for W7 failures; does not alter frozen tests."""
import json,os
from pathlib import Path
from dataclasses import asdict
import pytest
from sqlalchemy import create_engine,text
from style_rotation.data.asset_status import AssetStatusRepository
from style_rotation.data.unified import UnifiedAssetData
root=Path(__file__).resolve().parents[1]
out={}
os.environ['MIGRATORYBIRD_P1_TEST']='1'
from tests.integration.test_v030_status_recovery import test_real_eqr_recovery_is_scoped_replayable_and_survives_legacy_retry
original=AssetStatusRepository.adopt_legacy
observed=[]
def traced(self,*args,**kwargs):
 r=original(self,*args,**kwargs)
 observed.append(asdict(r))
 return r
with pytest.MonkeyPatch.context() as mp:
 mp.setattr(AssetStatusRepository,'adopt_legacy',traced)
 try:test_real_eqr_recovery_is_scoped_replayable_and_survives_legacy_retry(mp);out['eqr_test']='passed'
 except Exception as exc:out['eqr_test']={'type':type(exc).__name__,'message':str(exc)}
out['eqr_adopt_results']=observed
cfg=json.loads((root/'deployment/v030-runtime.json').read_bytes());e=create_engine(cfg['database_url'],hide_parameters=True)
assets=UnifiedAssetData(e,Path(cfg['output_root'])/'asset-data')
from uuid import UUID
sid=UUID('0a185cb9-d40c-554e-80e8-14a3e389b32b')
with e.connect() as c:
 c.execute(text('SET TRANSACTION READ ONLY'))
 out['unselectable_asset']=dict(c.execute(text('SELECT * FROM catalog.security WHERE security_sid=:sid'),{'sid':sid}).mappings().one())
try:out['unselectable_asset_status']=asdict(assets.status_reference(sid))
except Exception as exc:out['unselectable_asset_status']={'type':type(exc).__name__,'message':str(exc)}
from tests.unit.test_v025_framework_runtime import fixture
from style_rotation.strategy.framework_runtime import build_framework_targets
from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
doc,bundle,scores=fixture();plans=build_framework_targets(FrameworkExperimentSelection.model_validate(doc),bundle,scores,input_fingerprint='a'*64)
out['legacy_fixture_boundary']={'window':asdict(bundle.context.window),'first_decisions':[asdict(p.plan.decisions[0]) if p.plan.decisions else None for p in plans]}
(root/'reports/v0.30/p1/w7/failure-diagnostics.json').write_text(json.dumps(out,indent=2,default=str),encoding='utf8')
print(json.dumps({'eqr_test':out['eqr_test'],'eqr_observations':len(observed),'asset':out['unselectable_asset'],'boundary':out['legacy_fixture_boundary']['window']},default=str))
