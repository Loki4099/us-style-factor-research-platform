\set ON_ERROR_STOP on
BEGIN READ ONLY;

\o /tmp/v023_wp3_formal_xnys_v5.csv
COPY (
  SELECT session.session_date,
         session.open_at_utc,
         session.close_at_utc,
         session.is_early_close
    FROM catalog.calendar_session session
   WHERE session.calendar_version_id='71662bd1-3204-46ee-a5d5-f603ad0c09b0'
     AND session.session_date <= DATE '2026-06-30'
   ORDER BY session.session_date
) TO STDOUT WITH (FORMAT CSV, HEADER true);
\o

ROLLBACK;
