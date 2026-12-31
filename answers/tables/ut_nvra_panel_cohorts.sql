-- The same removals appear in Utah's official monthly totals. Never add the two tables.
WITH base AS (
  SELECT "Year", "State_Abbr", county_fips_2022,
         CAST(CAST(nullif(snapshot_date, 'ALL_SUPPRESSED') AS DATE) AS VARCHAR) AS snapshot_date,
         removal_reason, CAST(panel_removal_records AS BIGINT) AS records,
         k_suppressed IS NOT FALSE OR panel_removal_records IS NULL OR panel_removal_records < 11
           OR snapshot_date IS NULL OR snapshot_date = 'ALL_SUPPRESSED' AS hidden,
         panel_only_dimension, gold_overlap_guard
  FROM ut_nvra_panel_k11_rollup
  WHERE gold_overlap_guard = 'do_not_union_with_ut_nvra_monthly'
    AND (panel_removal_records > 0 OR panel_removal_records IS NULL)
), ranked AS (
  -- All cells are positive. An upstream mask guarantees only one record. The largest
  -- possible hidden cell has R - (n - 1) records after reserving one per other cell.
  SELECT *, count(*) FILTER (WHERE hidden) OVER cohort AS n_hidden,
         sum(CASE WHEN hidden THEN coalesce(records, 1) - 1 ELSE 0 END) OVER cohort AS excess,
         row_number() OVER (
           PARTITION BY "Year", "State_Abbr", county_fips_2022, snapshot_date, hidden
           ORDER BY records, removal_reason
         ) AS position_in_group
  FROM base
  WINDOW cohort AS (PARTITION BY "Year", "State_Abbr", county_fips_2022, snapshot_date)
), protected AS (
  -- One iteration suffices. The smallest visible sibling adds at least 11 - 1 to
  -- the ceiling. If none remains, the whole group is already hidden.
  SELECT *, hidden OR (position_in_group = 1 AND n_hidden > 0
                       AND (n_hidden = 1 OR excess + 1 < 11)) AS hide
  FROM ranked
)
SELECT "Year", "State_Abbr", county_fips_2022, snapshot_date,
       coalesce(snapshot_date, 'withheld') AS snapshot_key, snapshot_date IS NULL AS is_all_suppressed,
       removal_reason, CASE WHEN NOT hide THEN records END AS panel_removal_records,
       hide AS k_suppressed, CASE WHEN hide THEN 'k11_suppressed' ELSE 'none' END AS suppression_kind,
       panel_only_dimension, gold_overlap_guard
FROM protected
