-- Utah NVRA voter-removal panel cohorts by county, snapshot date, and removal reason.
-- Strictly separate companion Gold table (incremental_panel_only): NEVER union with state_removals
-- or ut_nvra_monthly, and keep k_suppressed cells NULL so hidden counts are never summed.
-- Complementary suppression hides the smallest visible sibling in any multi-cell county-month that
-- has exactly one suppressed row, preventing subtraction against Utah's published monthly totals.
WITH base AS (
  SELECT "Year", "State_Abbr", county_fips_2022, snapshot_date, removal_reason,
         CASE WHEN NOT (coalesce(k_suppressed, false) OR (panel_removal_records BETWEEN 1 AND 10) IS TRUE)
              THEN CAST(panel_removal_records AS BIGINT) END AS panel_removal_records,
         coalesce(k_suppressed, false) OR (panel_removal_records BETWEEN 1 AND 10) IS TRUE AS k_suppressed,
         suppression_kind, panel_only_dimension, gold_overlap_guard
  FROM ut_nvra_panel_k11_rollup
  WHERE gold_overlap_guard = 'do_not_union_with_ut_nvra_monthly'
    -- Keep upstream masks (NULL), but a zero cannot protect a hidden positive count.
    AND (panel_removal_records > 0 OR (k_suppressed AND panel_removal_records IS NULL))
), ranked AS (
  SELECT *,
         count(*) OVER (PARTITION BY "Year", "State_Abbr", county_fips_2022, snapshot_date) AS month_cells,
         count(*) FILTER (WHERE k_suppressed) OVER (PARTITION BY "Year", "State_Abbr", county_fips_2022, snapshot_date) AS month_suppressed,
         CASE WHEN NOT k_suppressed THEN
           row_number() OVER (
             PARTITION BY "Year", "State_Abbr", county_fips_2022, snapshot_date, k_suppressed
             ORDER BY panel_removal_records ASC NULLS LAST, removal_reason ASC
           )
         END AS visible_rank
  FROM base
)
SELECT "Year", "State_Abbr", county_fips_2022, snapshot_date, removal_reason,
       CASE WHEN k_suppressed OR (month_cells > 1 AND month_suppressed = 1 AND visible_rank = 1)
            THEN CAST(NULL AS BIGINT)
            ELSE panel_removal_records END AS panel_removal_records,
       k_suppressed OR (month_cells > 1 AND month_suppressed = 1 AND visible_rank = 1) AS k_suppressed,
       CASE WHEN k_suppressed OR (month_cells > 1 AND month_suppressed = 1 AND visible_rank = 1)
            THEN 'k11_suppressed'
            ELSE suppression_kind END AS suppression_kind,
       panel_only_dimension, gold_overlap_guard
FROM ranked
