\set ON_ERROR_STOP on
BEGIN READ ONLY;

\o /tmp/v023_wp2_formal_old5.csv
COPY (
  SELECT upper(asset.asset_key) AS symbol,
         bar.session_date,
         bar.open_raw,
         bar.high_raw,
         bar.low_raw,
         bar.close_raw,
         bar.adj_close,
         bar.open_adj,
         bar.high_adj,
         bar.low_adj,
         bar.close_adj,
         bar.adjustment_factor,
         bar.volume_raw,
         coalesce(action.cash_dividend, 0) AS cash_dividend,
         coalesce(action.split_ratio, 0) AS split_ratio,
         coalesce(gain.capital_gain_distribution, 0) AS capital_gain_distribution
    FROM data.daily_bar bar
    JOIN catalog.asset asset ON asset.asset_id=bar.asset_id
    LEFT JOIN data.corporate_action action
      ON action.dataset_publication_id=bar.dataset_publication_id
     AND action.asset_id=bar.asset_id
     AND action.effective_date=bar.session_date
    LEFT JOIN data.v023_capital_gain_distribution gain
      ON gain.dataset_publication_id=bar.dataset_publication_id
     AND gain.asset_id=bar.asset_id
     AND gain.effective_date=bar.session_date
   WHERE bar.dataset_publication_id='528886d4-42ed-4564-a079-80379a82812b'
   ORDER BY upper(asset.asset_key), bar.session_date
) TO STDOUT WITH (FORMAT CSV, HEADER true);
\o

ROLLBACK;
