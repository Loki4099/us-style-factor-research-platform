"""Reviewed CTVA migration, using archived issuer terms and the existing sole asset heads.

Prepare without --apply; activation requires the completed source/database backup.
This is an explicit migration, not a symbol override in the recurring strategy.
"""
import argparse
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from decimal import Decimal
import json
from pathlib import Path
from uuid import UUID, NAMESPACE_URL, uuid5

import pandas as pd
from sqlalchemy import create_engine, text
from style_rotation.core.canonical import canonicalize, sha256_hexdigest
from style_rotation.data.security_distribution import SecurityDistribution, publish_distribution
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.complete_history import rebuild_complete_history
from style_rotation.data.market_correction import publish_correction
from style_rotation.data.baseline import RevisionInput
from style_rotation.data.ready_market import preparation_references, prepare_pending
from style_rotation.data.publication_readiness import publication


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    report=root/'reports/v0.30/p1/spinoff-reuse-repair-20261008'
    cfg=json.loads((root/'deployment/v030-runtime.json').read_text(encoding='utf-8'))
    engine=create_engine(cfg['database_url'],hide_parameters=True)
    data_root=Path(cfg['output_root'])/'asset-data'
    assets=UnifiedAssetData(engine,data_root,historical_assembly=True)
    lake=DockerVolumeBlobStore()
    terms=json.loads((report/'issuer-terms.json').read_text())
    completion=json.loads((report/'issuer-evidence.json').read_text())[2]
    for record in (terms,completion):
        import hashlib
        assert record['status']==200
        assert hashlib.sha256(lake.read(record['sha256'])).hexdigest()==record['sha256']
    mother=UUID('892e63dd-9b00-59ed-8e32-77055d780fbc')
    child=UUID('30e5018f-b849-5a0c-a9b0-f287e82f2904')
    listing=UUID('6e8ea839-77e5-519a-9fa8-b8d8e1b91c67')
    today=datetime.now(UTC)
    child_ref=assets.security_reference(child,as_of=today.date(),known_at=today)
    assert len(child_ref.parts)==1
    child_part=child_ref.parts[0]
    child_frame=assets.read_security(child_ref)
    quote=child_frame.loc[pd.to_datetime(child_frame.session_date).dt.date.eq(date(2026,10,1))]
    assert len(quote)==1
    q=quote.iloc[0]
    child_open=Decimal(str(q.open_provider_split_normalized*q.close_as_traded/q.close_provider_split_normalized))
    known=max(datetime.fromisoformat(r['fetched_at']) for r in (terms,completion))
    event=SecurityDistribution(UUID(int=0),'CTVA-VYLR-20261001',mother,child,
        date(2026,10,1),date(2026,10,1),date(2026,10,1),Decimal(1),'USD',known,
        UUID(terms['snapshot_id']),terms['sha256'],child_open,Decimal(str(q.close_as_traded)),
        child_part.dataset_revision_id,child_part.revision_fingerprint,child_part.knowledge_cutoff_at,
        Decimal('6.665'),UUID(completion['snapshot_id']),completion['sha256'])
    event=replace(event,revision_id=uuid5(NAMESPACE_URL,'security_distribution.v1'+sha256_hexdigest(
        {k:v for k,v in asdict(event).items() if k!='revision_id'})))
    plan=dict(event=json.loads(json.dumps(asdict(event),default=str)),disclosures=[
        'Event knowledge time is local evidence capture; historical result is a corrected reconstruction.',
        'Ordinary CTVA trades through September 30 carry the right; CTVA WI is not selected.',
        'Daily-bar simulation assumes delivered regular-way shares can execute at the October 1 open; actual broker fills are separate.',
        'The pseudo-split 6.665 changes vendor coordinates, not the 1:1 entitlement.'
    ])
    (report/'distribution-migration-plan.json').write_text(json.dumps(plan,indent=2),encoding='utf-8')
    print(json.dumps(dict(event=event.event_key,revision=str(event.revision_id),child_open=str(event.child_open),
        child_close=str(event.child_close),apply=args.apply)),flush=True)
    if not args.apply:
        return
    backup=json.loads(Path('C:/ProgramData/MigratoryBird/v030/backups/spinoff-reuse-20261008/backup.json').read_text())
    assert backup['archive_listing_valid'] and backup['database_sha256']
    with publication(engine,'distribution-migration',
            {'research_us_stock_sp500_historical','production_us_stock_sp500'},
            {str(mother),str(child)}) as batch:
        with engine.connect() as c:
            prior=c.scalar(text('SELECT revision_id FROM data.security_distribution_head WHERE event_key=:key'),dict(key=event.event_key))
        publish_distribution(engine,event,expected_revision_id=prior)
        old_ref=assets.reference(listing,'market_daily_bar')
        old=assets.read(old_ref)
        with engine.connect() as c:
            listing_row=dict(c.execute(text('SELECT * FROM catalog.listing WHERE listing_sid=:id'),dict(id=listing)).mappings().one())
            source=dict(c.execute(text('SELECT * FROM data.dataset_revision WHERE dataset_revision_id=:id'),dict(id=old_ref.dataset_revision_id)).mappings().one())
            generation=c.scalar(text("SELECT generation FROM data.asset_dimension_head WHERE listing_sid=:id AND dimension_key='market_daily_bar'"),dict(id=listing))
        event_rows = old.loc[pd.to_datetime(old.session_date).dt.date.eq(event.effective_session)]
        if "distribution_revision_id" in event_rows and set(event_rows.distribution_revision_id)=={str(event.revision_id)}:
            prepared=prepare_pending(assets,preparation_references(assets,security_sids={mother,child}))
            batch['references']=dict(event=event.fingerprint,market=str(old_ref.dataset_revision_id),prepared=prepared,reused=True)
            print(json.dumps(batch['references'],default=str),flush=True)
            return
        corrected,raw_input=rebuild_complete_history(engine,lake,listing_row,old,
            max(pd.to_datetime(old.session_date).max().date(),date(2026,10,7)),minimum_fetched_at=known)
        source['knowledge_cutoff_at']=max(source['knowledge_cutoff_at'],known,child_part.knowledge_cutoff_at)
        inputs=(raw_input,RevisionInput('source_snapshot',event.source_snapshot_id,event.source_fingerprint,'issuer_distribution',1),
            RevisionInput('source_snapshot',event.completion_snapshot_id,event.completion_fingerprint,'distribution_completed',2),
            RevisionInput('dataset_revision',event.child_price_revision_id,event.child_price_fingerprint,'distribution_valuation',3))
        revision=publish_correction(assets,corrected,old_ref,source,[event.fingerprint],
            policy='reviewed_distribution_full_history.v1',extra_inputs=inputs)
        assets.publish_market(listing,revision,expected_generation=generation)
        refs=preparation_references(assets,security_sids={mother,child})
        prepared=prepare_pending(assets,refs)
        batch['references']=dict(event=event.fingerprint,market=str(revision),prepared=prepared)
        plan.update(result=batch['references'])
        (report/'distribution-migration-result.json').write_text(json.dumps(plan,indent=2,default=str),encoding='utf-8')
        print(json.dumps(batch['references'],default=str),flush=True)

if __name__=='__main__':
    main()
