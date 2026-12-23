-- Campaign contributions per state and year, from Colorado and New York.
WITH money AS (
  SELECT 'co_tracer' AS source, * FROM co_contributions
  UNION ALL
  SELECT 'ny_socrata', * FROM ny_contributions
)
SELECT "Year", "State_Abbr", source AS state_cf_source, sum(txn) AS state_cf_txn_count, sum(dollars) AS state_cf_total_dollars,
       sum(small_txn) AS state_cf_small_txn_count_le200, sum(small_dollars) AS state_cf_small_txn_dollars_le200
FROM money
GROUP BY "Year", "State_Abbr", source
