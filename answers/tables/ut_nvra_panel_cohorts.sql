-- Utah NVRA voter-removal panel cohorts by county, snapshot date, and removal reason.
-- Strictly separate companion Gold table (incremental_panel_only): NEVER union with state_removals
-- or ut_nvra_monthly, and keep k_suppressed cells NULL so hidden counts are never summed.
SELECT "Year", "State_Abbr", county_fips_2022, snapshot_date, removal_reason,
       CASE WHEN NOT coalesce(k_suppressed, false) THEN CAST(panel_removal_records AS BIGINT) END AS panel_removal_records,
       coalesce(k_suppressed, false) AS k_suppressed,
       suppression_kind, panel_only_dimension, gold_overlap_guard
FROM ut_nvra_panel_k11_rollup
WHERE gold_overlap_guard = 'do_not_union_with_ut_nvra_monthly'
