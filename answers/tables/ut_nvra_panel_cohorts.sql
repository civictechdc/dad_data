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
), cohorts AS (
  -- Upstream nulls already passed the two-dimensional check. For raw counts,
  -- reserve one record per hidden cell before checking the remaining total.
  SELECT *, count(*) FILTER (WHERE hidden) OVER cohort AS n_hidden,
         sum(CASE WHEN hidden AND records IS NOT NULL THEN records - 1 END) OVER cohort AS excess,
         min(CASE WHEN NOT hidden THEN records END) OVER cohort AS smallest_visible
  FROM base
  WINDOW cohort AS (PARTITION BY "Year", "State_Abbr", county_fips_2022, snapshot_date)
), pass1 AS (
  -- Hide every tie. With raw hidden counts, a visible 11 would prove that
  -- no hidden companion reached 11, even when the residual is large enough.
  SELECT *, hidden OR (records = smallest_visible
                       AND (n_hidden = 1 OR (excess + 1 <= 11) IS TRUE
                            OR (excess IS NOT NULL AND smallest_visible = 11))) AS hide1
  FROM cohorts
), pass2_stats AS (
  -- Re-check raw-count slack after pass1 hides a companion (e.g., [1, 11] or [1, 1, 11]).
  SELECT *, count(*) FILTER (WHERE hide1) OVER cohort AS n_hide1,
         sum(CASE WHEN hide1 AND records IS NOT NULL THEN records - 1 END) OVER cohort AS excess1,
         min(CASE WHEN NOT hide1 THEN records END) OVER cohort AS next_visible,
         bool_or(hidden AND records IS NULL) OVER cohort AS has_upstream_null
  FROM pass1
  WINDOW cohort AS (PARTITION BY "Year", "State_Abbr", county_fips_2022, snapshot_date)
), protected AS (
  SELECT *, hide1 OR (NOT has_upstream_null AND records = next_visible
                      AND (n_hide1 = 1 OR (excess1 + 1 <= 11) IS TRUE)) AS hide
  FROM pass2_stats
)
SELECT "Year", "State_Abbr", county_fips_2022, snapshot_date,
       coalesce(snapshot_date, 'withheld') AS snapshot_key, snapshot_date IS NULL AS is_all_suppressed,
       removal_reason, CASE WHEN NOT hide THEN records END AS panel_removal_records,
       hide AS k_suppressed, CASE WHEN hide THEN 'k11_suppressed' ELSE 'none' END AS suppression_kind,
       panel_only_dimension, gold_overlap_guard
FROM protected
