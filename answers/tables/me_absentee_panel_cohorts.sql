-- Maine absentee panel cohorts (county x party x status x reason and snapshot trajectories).
-- Strictly separate companion Gold table (incremental_panel_only): NEVER union with state_mail_ballots
-- or me_absentee_summary, and keep k_suppressed cells NULL so hidden counts are never summed.
SELECT "Year", "State_Abbr", county_fips_2022, snapshot_date,
       'county_party_status_reason' AS cohort_view,
       ballot_status, party, status_reason,
       CASE WHEN NOT coalesce(k_suppressed, false) THEN CAST(panel_ballot_records AS BIGINT) END AS panel_ballot_records,
       coalesce(k_suppressed, false) AS k_suppressed,
       suppression_kind, panel_only_dimension, gold_overlap_guard
FROM me_absentee_panel_k11_rollup
WHERE gold_overlap_guard = 'do_not_union_with_me_absentee_summary'
UNION ALL
SELECT "Year", "State_Abbr", county_fips_2022, snapshot_date,
       'snapshot_trajectory' AS cohort_view,
       ballot_status, 'ALL_PARTIES_UNSPLIT' AS party, 'ALL_REASONS_UNSPLIT' AS status_reason,
       CASE WHEN NOT coalesce(k_suppressed, false) THEN CAST(panel_ballot_records AS BIGINT) END AS panel_ballot_records,
       coalesce(k_suppressed, false) AS k_suppressed,
       suppression_kind, panel_only_dimension, gold_overlap_guard
FROM me_absentee_panel_trajectory_k11_rollup
WHERE gold_overlap_guard = 'do_not_union_with_me_absentee_summary'
