-- v0.30 P0 reviewable design, not an activated migration.
-- Requires the preserved v0.26 catalog/data/lineage/ops tables.
-- Evaluate in an isolated restored database inside BEGIN/ROLLBACK only during P0.
CREATE TABLE ops.collection_source (
 source_key text PRIMARY KEY,
 provider_key text NOT NULL,
 dataset_key text NOT NULL REFERENCES data.dataset_definition(dataset_key),
 adapter_version text NOT NULL,
 contract_fingerprint char(64) NOT NULL CHECK(contract_fingerprint ~ '^[0-9a-f]{64}$'),
 minimum_request_spacing_ms integer NOT NULL CHECK(minimum_request_spacing_ms>=0),
 request_timeout_seconds integer NOT NULL CHECK(request_timeout_seconds BETWEEN 1 AND 300),
 maximum_attempts integer NOT NULL CHECK(maximum_attempts BETWEEN 1 AND 10),
 cooldown_until timestamptz,
 enabled boolean NOT NULL DEFAULT false,
 policy_document jsonb NOT NULL CHECK(jsonb_typeof(policy_document)='object'),
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ops.collection_job (
 job_id uuid PRIMARY KEY,
 source_key text NOT NULL REFERENCES ops.collection_source(source_key),
 scope_artifact_id uuid NOT NULL REFERENCES lineage.artifact(artifact_id),
 job_kind text NOT NULL CHECK(job_kind IN ('incremental','backfill','revalidate','normalize','publish')),
 window_start date NOT NULL,
 window_end_exclusive date NOT NULL CHECK(window_end_exclusive>window_start),
 idempotency_key char(64) NOT NULL UNIQUE CHECK(idempotency_key ~ '^[0-9a-f]{64}$'),
 status text NOT NULL CHECK(status IN ('pending','running','retry_wait','blocked','failed','completed','cancelled')),
 attempt_count integer NOT NULL DEFAULT 0 CHECK(attempt_count>=0),
 next_attempt_at timestamptz NOT NULL,
 lease_owner text,
 lease_expires_at timestamptz,
 fencing_token bigint NOT NULL DEFAULT 0 CHECK(fencing_token>=0),
 heartbeat_at timestamptz,
 failure_code text,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 CHECK ((status='running' AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)
     OR (status<>'running' AND lease_owner IS NULL AND lease_expires_at IS NULL))
);
CREATE INDEX collection_job_due_idx ON ops.collection_job(next_attempt_at,source_key) WHERE status IN ('pending','retry_wait');
CREATE INDEX collection_job_lease_idx ON ops.collection_job(lease_expires_at) WHERE status='running';
CREATE TABLE ops.collection_dependency (
 job_id uuid NOT NULL REFERENCES ops.collection_job(job_id),
 required_job_id uuid NOT NULL REFERENCES ops.collection_job(job_id),
 role text NOT NULL,
 PRIMARY KEY(job_id,required_job_id,role),
 CHECK(job_id<>required_job_id)
);
CREATE TABLE ops.collection_attempt (
 attempt_id uuid PRIMARY KEY,
 job_id uuid NOT NULL REFERENCES ops.collection_job(job_id),
 ordinal integer NOT NULL CHECK(ordinal>0),
 fencing_token bigint NOT NULL CHECK(fencing_token>0),
 subject_key text NOT NULL,
 started_at timestamptz NOT NULL,
 finished_at timestamptz,
 outcome text NOT NULL CHECK(outcome IN ('running','fetched','cached','empty','rejected','failed')),
 source_snapshot_id uuid REFERENCES data.source_snapshot(snapshot_id),
 refresh_run_id uuid REFERENCES ops.data_refresh_run(data_refresh_run_id),
 http_status integer CHECK(http_status BETWEEN 100 AND 599),
 failure_code text,
 detail jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(detail)='object'),
 UNIQUE(job_id,ordinal),
 CHECK(finished_at IS NULL OR finished_at>=started_at),
 CHECK((outcome='running' AND finished_at IS NULL) OR (outcome<>'running' AND finished_at IS NOT NULL)),
 CHECK(outcome NOT IN ('fetched','cached','empty') OR source_snapshot_id IS NOT NULL)
);
CREATE TABLE data.raw_blob (
 content_hash char(64) PRIMARY KEY CHECK(content_hash ~ '^[0-9a-f]{64}$'),
 relative_path text NOT NULL UNIQUE,
 byte_count bigint NOT NULL CHECK(byte_count>=0),
 media_type text NOT NULL,
 persisted_at timestamptz NOT NULL,
 CHECK(relative_path<>'' AND relative_path !~ '(^[/\\]|(^|[/\\])\.\.([/\\]|$)|:)')
);
CREATE TABLE data.source_snapshot_blob (
 snapshot_id uuid NOT NULL REFERENCES data.source_snapshot(snapshot_id),
 role text NOT NULL,
 ordinal integer NOT NULL CHECK(ordinal>=0),
 content_hash char(64) NOT NULL REFERENCES data.raw_blob(content_hash),
 PRIMARY KEY(snapshot_id,role,ordinal)
);
CREATE TABLE data.market_observation_revision (
 observation_id uuid PRIMARY KEY,
 listing_sid uuid NOT NULL REFERENCES catalog.listing(listing_sid),
 session_date date NOT NULL,
 interval_key text NOT NULL CHECK(interval_key='1d'),
 source_key text NOT NULL REFERENCES ops.collection_source(source_key),
 source_snapshot_id uuid NOT NULL REFERENCES data.source_snapshot(snapshot_id),
 price_basis text NOT NULL CHECK(price_basis IN ('as_traded','provider_split_normalized')),
 currency char(3) NOT NULL CHECK(currency ~ '^[A-Z]{3}$'),
 open numeric(38,18) NOT NULL CHECK(open>0),
 high numeric(38,18) NOT NULL CHECK(high>0),
 low numeric(38,18) NOT NULL CHECK(low>0),
 close numeric(38,18) NOT NULL CHECK(close>0),
 volume numeric(38,8) NOT NULL CHECK(volume>=0),
 source_published_at timestamptz,
 first_observed_at timestamptz NOT NULL,
 parser_version text NOT NULL,
 content_fingerprint char(64) NOT NULL CHECK(content_fingerprint ~ '^[0-9a-f]{64}$'),
 predecessor_id uuid,
 recorded_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(listing_sid,session_date,interval_key,source_key,price_basis,parser_version,content_fingerprint),
 UNIQUE(observation_id,listing_sid,session_date,interval_key,source_key,price_basis),
 FOREIGN KEY(predecessor_id,listing_sid,session_date,interval_key,source_key,price_basis)
 REFERENCES data.market_observation_revision(observation_id,listing_sid,session_date,interval_key,source_key,price_basis),
 CHECK(predecessor_id IS NULL OR predecessor_id<>observation_id),
 CHECK(high>=greatest(open,close) AND low<=least(open,close) AND high>=low),
 CHECK(first_observed_at<=recorded_at),
 CHECK(open NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric)
 AND high NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric)
 AND low NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric)
 AND close NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric)
 AND volume NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric))
);
CREATE INDEX market_observation_asof_idx ON data.market_observation_revision(listing_sid,session_date,first_observed_at DESC);
CREATE INDEX market_observation_source_idx ON data.market_observation_revision(source_snapshot_id);
CREATE TABLE data.corporate_action_revision (
 action_revision_id uuid PRIMARY KEY,
 listing_sid uuid NOT NULL REFERENCES catalog.listing(listing_sid),
 source_key text NOT NULL REFERENCES ops.collection_source(source_key),
 source_event_key text NOT NULL,
 event_kind text NOT NULL CHECK(event_kind IN ('cash_dividend','capital_gain_distribution','split','adjustment_evidence')),
 effective_session date NOT NULL,
 source_snapshot_id uuid NOT NULL REFERENCES data.source_snapshot(snapshot_id),
 source_published_at timestamptz,
 first_observed_at timestamptz NOT NULL,
 cash_amount numeric(38,18),
 currency char(3),
 split_ratio numeric(38,18),
 evidence_document jsonb NOT NULL CHECK(jsonb_typeof(evidence_document)='object'),
 parser_version text NOT NULL,
 content_fingerprint char(64) NOT NULL CHECK(content_fingerprint ~ '^[0-9a-f]{64}$'),
 predecessor_id uuid,
 recorded_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(listing_sid,source_key,source_event_key,parser_version,content_fingerprint),
 UNIQUE(action_revision_id,listing_sid,source_key,source_event_key),
 FOREIGN KEY(predecessor_id,listing_sid,source_key,source_event_key)
 REFERENCES data.corporate_action_revision(action_revision_id,listing_sid,source_key,source_event_key),
 CHECK(predecessor_id IS NULL OR predecessor_id<>action_revision_id),
 CHECK(first_observed_at<=recorded_at),
 CHECK(currency IS NULL OR currency ~ '^[A-Z]{3}$'),
 CHECK((event_kind IN ('cash_dividend','capital_gain_distribution') AND cash_amount IS NOT NULL AND cash_amount>=0 AND currency IS NOT NULL AND split_ratio IS NULL)
 OR (event_kind='split' AND split_ratio IS NOT NULL AND split_ratio>0 AND cash_amount IS NULL)
 OR (event_kind='adjustment_evidence' AND cash_amount IS NULL AND split_ratio IS NULL)),
 CHECK(cash_amount IS NULL OR cash_amount NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric)),
 CHECK(split_ratio IS NULL OR split_ratio NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric))
);
CREATE TABLE ops.collection_coverage (
 coverage_id uuid PRIMARY KEY,
 source_key text NOT NULL REFERENCES ops.collection_source(source_key),
 scope_artifact_id uuid NOT NULL REFERENCES lineage.artifact(artifact_id),
 usage_profile text NOT NULL CHECK(usage_profile IN ('research_backtest','production_current')),
 subject_key text NOT NULL,
 window_start date NOT NULL,
 window_end_exclusive date NOT NULL CHECK(window_end_exclusive>window_start),
 calendar_revision_id uuid REFERENCES data.dataset_revision(dataset_revision_id),
 policy_fingerprint char(64) NOT NULL CHECK(policy_fingerprint ~ '^[0-9a-f]{64}$'),
 status text NOT NULL CHECK(status IN ('complete','partial','not_applicable','unavailable','rejected')),
 expected_count integer NOT NULL CHECK(expected_count>=0),
 observed_count integer NOT NULL CHECK(observed_count>=0 AND observed_count<=expected_count),
 dataset_revision_id uuid REFERENCES data.dataset_revision(dataset_revision_id),
 detail jsonb NOT NULL CHECK(jsonb_typeof(detail)='object'),
 assessed_at timestamptz NOT NULL,
 CHECK(status<>'complete' OR (observed_count=expected_count AND dataset_revision_id IS NOT NULL))
);
CREATE INDEX collection_coverage_subject_idx ON ops.collection_coverage(source_key,subject_key,usage_profile,window_start,assessed_at DESC);
CREATE TABLE ops.collection_gap (
 gap_id uuid PRIMARY KEY,
 source_key text NOT NULL REFERENCES ops.collection_source(source_key),
 scope_artifact_id uuid NOT NULL REFERENCES lineage.artifact(artifact_id),
 subject_key text NOT NULL,
 usage_profile text NOT NULL CHECK(usage_profile IN ('research_backtest','production_current')),
 session_date date NOT NULL,
 reason_code text NOT NULL,
 status text NOT NULL CHECK(status IN ('open','retry_wait','blocked','resolved','not_applicable')),
 first_observed_at timestamptz NOT NULL,
 last_observed_at timestamptz NOT NULL CHECK(last_observed_at>=first_observed_at),
 next_attempt_at timestamptz,
 resolved_revision_id uuid REFERENCES data.dataset_revision(dataset_revision_id),
 resolution_evidence jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(resolution_evidence)='object'),
 UNIQUE(source_key,scope_artifact_id,subject_key,usage_profile,session_date,reason_code),
 CHECK(status<>'resolved' OR resolved_revision_id IS NOT NULL)
);
CREATE INDEX collection_gap_due_idx ON ops.collection_gap(next_attempt_at) WHERE status IN ('open','retry_wait');
-- Domain rows above describe accepted normalized facts; bad/raw observations remain source snapshots + findings.
-- Publication must bind the exact observation/action IDs in a hashed selection manifest via dataset_revision_input.
-- SQL cannot validate filesystem hashes, calendar completeness, same-unit upstream semantics, arbitrary dependency DAG
-- cycles or legal availability. Those are mandatory P1 service gates; no table alone authorizes publishing a head.
CREATE FUNCTION data.v030_reject_immutable_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'v030 immutable evidence cannot be updated or deleted'; END; $$;
CREATE TRIGGER v030_market_immutable BEFORE UPDATE OR DELETE ON data.market_observation_revision FOR EACH ROW EXECUTE FUNCTION data.v030_reject_immutable_change();
CREATE TRIGGER v030_actions_immutable BEFORE UPDATE OR DELETE ON data.corporate_action_revision FOR EACH ROW EXECUTE FUNCTION data.v030_reject_immutable_change();
CREATE TRIGGER v030_raw_immutable BEFORE UPDATE OR DELETE ON data.raw_blob FOR EACH ROW EXECUTE FUNCTION data.v030_reject_immutable_change();
CREATE TRIGGER v030_snapshot_blob_immutable BEFORE UPDATE OR DELETE ON data.source_snapshot_blob FOR EACH ROW EXECUTE FUNCTION data.v030_reject_immutable_change();
CREATE TRIGGER v030_coverage_immutable BEFORE UPDATE OR DELETE ON ops.collection_coverage FOR EACH ROW EXECUTE FUNCTION data.v030_reject_immutable_change();
