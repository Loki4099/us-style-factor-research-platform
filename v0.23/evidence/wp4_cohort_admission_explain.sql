SET statement_timeout = '180s';
SET work_mem = '4MB';

EXPLAIN (ANALYZE, BUFFERS, SETTINGS, SUMMARY, FORMAT TEXT)
WITH cohort_security AS (
  SELECT DISTINCT interval.security_id
    FROM experiment.v022_cohort_eligibility_interval interval
   WHERE interval.evaluation_cohort_version_id =
         'fdebb07f-eca1-58c4-9681-d4262f6a952d'
), cohort_session AS (
  SELECT session.ordinal, session.session_date
    FROM experiment.v022_evaluation_cohort_session session
   WHERE session.evaluation_cohort_version_id =
         'fdebb07f-eca1-58c4-9681-d4262f6a952d'
), session_bar AS (
  SELECT cohort_security.security_id, session.ordinal, session.session_date,
         (
           bar.dataset_publication_id IS NOT NULL AND bar.volume_raw > 0 AND
           LEAST(
             bar.open_raw, bar.high_raw, bar.low_raw, bar.close_raw,
             bar.adj_close, bar.open_adj, bar.high_adj, bar.low_adj,
             bar.close_adj, bar.adjustment_factor
           ) > 0
         ) AS is_usable
    FROM cohort_security
    JOIN catalog.security security
      ON security.security_id = cohort_security.security_id
    CROSS JOIN cohort_session session
    LEFT JOIN data.daily_bar bar
      ON bar.dataset_publication_id =
           '26a0cf1f-b222-5df6-921c-323c9f60ec6b'
     AND bar.asset_id = security.legacy_asset_id
     AND bar.session_date = session.session_date
), rolling_readiness AS (
  SELECT session_bar.*,
         count(*) OVER (
           PARTITION BY security_id ORDER BY ordinal
           ROWS BETWEEN 503 PRECEDING AND CURRENT ROW
         ) AS rolling_session_count,
         count(*) FILTER (WHERE is_usable) OVER (
           PARTITION BY security_id ORDER BY ordinal
           ROWS BETWEEN 503 PRECEDING AND CURRENT ROW
         ) AS rolling_usable_count
    FROM session_bar
), interval_session AS (
  SELECT interval.security_id, session.session_date,
         interval.is_tradable, interval.valuation_state,
         interval.is_warmup_ready
    FROM experiment.v022_cohort_eligibility_interval interval
    JOIN cohort_session session
      ON session.session_date BETWEEN
           interval.effective_start AND interval.effective_end
   WHERE interval.evaluation_cohort_version_id =
         'fdebb07f-eca1-58c4-9681-d4262f6a952d'
)
SELECT count(*) FILTER (
         WHERE (interval_session.is_tradable OR
                interval_session.valuation_state = 'live')
           AND NOT rolling_readiness.is_usable
       ) AS invalid_live_count,
       count(*) FILTER (
         WHERE interval_session.is_warmup_ready AND NOT (
           rolling_readiness.rolling_session_count = 504 AND
           rolling_readiness.rolling_usable_count = 504
         )
       ) AS invalid_ready_count
  FROM interval_session
  JOIN rolling_readiness
    ON rolling_readiness.security_id = interval_session.security_id
   AND rolling_readiness.session_date = interval_session.session_date;
