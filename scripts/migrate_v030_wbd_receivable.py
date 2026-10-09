"""Reviewed WBD closure migration; no assumed broker receipt date."""
import json
from dataclasses import asdict,replace
from datetime import UTC,date,datetime
from pathlib import Path
from uuid import UUID,NAMESPACE_URL,uuid5
import pandas as pd
from sqlalchemy import create_engine,text
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_status import AssetStatusRepository,_document
from style_rotation.data.reviewed_lifecycle import terminal_status
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.data.publication_readiness import publication
from style_rotation.data.market_correction import publish_correction
from style_rotation.data.baseline import RevisionInput
from style_rotation.data.ready_market import preparation_references,prepare_pending
from style_rotation.persistence.v030_migration import upgrade_candidate


def main():
    out=Path('reports/v0.30/p1/spinoff-reuse-repair-20261008')
    cfg=json.loads(Path('deployment/v030-runtime.json').read_bytes())
    upgrade_candidate(cfg['database_url'])
    engine=create_engine(cfg['database_url'],hide_parameters=True)
    assets=UnifiedAssetData(engine,Path(cfg['output_root'])/'asset-data',historical_assembly=True)
    sources=json.loads((out/'wbd-evidence.json').read_bytes())
    assert all(r['status']==200 for r in sources)
    known=max(datetime.fromisoformat(r['fetched_at']) for r in sources)
    sid=UUID('8b9e9e4a-c6bd-5c3c-a52f-876d4383b938');stop=date(2026,10,6)
    document=dict(cash_accounting_policy='fixed_cash_receivable.v1',settlement_leg_count=1,
        receipt_evidence=None,receipt_disclosure='Actual cash receipt unknown; not spendable.',
        issuer_sources=sources,settlement_legs=[dict(leg_kind='cash',currency='USD',
        valuation_policy='fixed_cash',cash_amount_per_source_share='31.01666668',
        target_security_id=None,quantity_per_source_share=None)])
    evidence=dict(security_sid=str(sid),event_type='cash_merger',effective_session=str(stop),
        last_trading_session='2026-10-05',settlement_session=None,known_at=known.isoformat(),
        settlement_document=document)
    fp=sha256_hexdigest(evidence);eid=uuid5(NAMESPACE_URL,'reviewed_lifecycle:'+fp)
    (out/'wbd-migration-plan.json').write_text(json.dumps(evidence,indent=2),encoding='utf-8')
    with publication(engine,'cash-merger-migration',
            {'research_us_stock_sp500_historical','production_us_stock_sp500_current'},{str(sid)}) as batch:
        with engine.begin() as c:
            for r in sources:
                assert c.scalar(text('SELECT content_hash FROM data.source_snapshot WHERE snapshot_id=:id'),
                    dict(id=UUID(r['snapshot_id'])))==r['sha256']
            old=c.scalar(text("SELECT lifecycle_event_id FROM data.reviewed_lifecycle_head WHERE event_key='WBD-cash-merger-20261006'"))
            if old is not None and old!=eid:raise ValueError('reviewed_cash_merger_changed_requires_explicit_migration')
            c.execute(text("""INSERT INTO catalog.security_lifecycle_event
                (lifecycle_event_id,lifecycle_revision_id,security_sid,event_type,known_at,
                 effective_session,last_trading_session,settlement_session,settlement_document,evidence_fingerprint)
                VALUES(:id,:id,:sid,'cash_merger',:known,:stop,'2026-10-05',NULL,CAST(:doc AS jsonb),:fp)
                ON CONFLICT(lifecycle_event_id) DO NOTHING"""),
                dict(id=eid,sid=sid,known=known,stop=stop,doc=json.dumps(document),fp=fp))
            c.execute(text("""INSERT INTO data.reviewed_lifecycle_head
                VALUES('WBD-cash-merger-20261006',:id,:source,:hash)
                ON CONFLICT(event_key) DO NOTHING"""),
                dict(id=eid,source=UUID(sources[1]['snapshot_id']),hash=sources[1]['sha256']))
        ref=assets.security_reference(sid,as_of=datetime.now(UTC).date(),known_at=datetime.now(UTC))
        assert len(ref.parts)==1
        part=ref.parts[0];frame=assets.read(part)
        wrong=pd.to_datetime(frame.session_date).dt.date.ge(stop)
        removed=int(wrong.sum())
        if removed:
            corrected=frame.loc[~wrong].copy()
            assert pd.to_datetime(corrected.session_date).max().date()==date(2026,10,5)
            with engine.connect() as c:
                meta=dict(c.execute(text('SELECT * FROM data.dataset_revision WHERE dataset_revision_id=:id'),dict(id=part.dataset_revision_id)).mappings().one())
                generation=c.scalar(text("SELECT generation FROM data.asset_dimension_head WHERE listing_sid=:id AND dimension_key='market_daily_bar'"),dict(id=part.listing_sid))
            meta['knowledge_cutoff_at']=max(meta['knowledge_cutoff_at'],known)
            rid=publish_correction(assets,corrected,part,meta,[fp],policy='reviewed_last_trading_session.v1',
                extra_inputs=tuple(RevisionInput('source_snapshot',UUID(r['snapshot_id']),r['sha256'],'official_cash_merger',i) for i,r in enumerate(sources)))
            assets.publish_market(part.listing_sid,rid,expected_generation=generation)
        repo=AssetStatusRepository(engine);before=repo.reference(sid)
        if not any('reviewed_cash_merger_receivable' in i.reason_codes for i in before.intervals):
            review=dict(policy='official_cash_merger_termination.v1',previous_status=_document(before),event=evidence)
            status=terminal_status(before,stop=stop,known=known)
            status=replace(status,source_kind='reviewed_lifecycle',source_revision_id=eid,
                source_fingerprint=sha256_hexdigest(review))
            repo.publish_recovery(before,status,review)
        prepared=prepare_pending(assets,preparation_references(assets,security_sids={sid}))
        batch['references']=dict(event=str(eid),removed_nontrading_rows=removed,prepared=prepared,receipt_session=None)
        (out/'wbd-migration-result.json').write_text(json.dumps(batch['references'],indent=2),encoding='utf-8')
        print(json.dumps(batch['references']),flush=True)

if __name__=='__main__':main()
