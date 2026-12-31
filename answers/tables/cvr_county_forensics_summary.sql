-- County, city, and statewide ballot-record residual-vote summaries by trust lane.
-- Existing mirrors may have raw counts. New separable mirrors mask both
-- components together. Combined-only and quarantined files have no split to hide.
WITH protected AS (
  SELECT *, ((all_contests_overvotes > 0 AND all_contests_overvotes < 11)
             OR (residual_reporting_mode = 'separable_explicit' AND all_contests_overvotes IS NULL
                 AND all_contests_ballot_evaluations IS NOT NULL AND reconciliation_grade IS DISTINCT FROM 'overcount_quarantined')) IS TRUE
             AS is_suppressed
  FROM silver_cvr_county_forensics_rollup
)
SELECT "Year", "State_Abbr", geo_code, election_type, trust_lane, county_fips_2022, geo_grain,
       canonical_geo_label, election_label, source_trust, reconciled_vs_official,
       canonical_source_group, residual_reporting_mode, cvr_contest_scope, partial_cvr_coverage,
       partial_reason, top_contest_name, top_contest_ballots_evaluated,
       CASE WHEN NOT is_suppressed OR top_contest_residual_votes = 0 OR top_contest_residual_votes >= 11 THEN top_contest_residual_votes END AS top_contest_residual_votes,
       CASE WHEN NOT is_suppressed OR top_contest_residual_votes = 0 OR top_contest_residual_votes >= 11 THEN top_contest_residual_vote_rate END AS top_contest_residual_vote_rate,
       all_contests_ballot_evaluations,
       CASE WHEN NOT is_suppressed THEN all_contests_undervotes END AS all_contests_undervotes,
       CASE WHEN NOT is_suppressed THEN all_contests_overvotes END AS all_contests_overvotes,
       CASE WHEN NOT is_suppressed OR all_contests_residual_votes >= 11 THEN all_contests_residual_votes END AS all_contests_residual_votes,
       CASE WHEN NOT is_suppressed OR all_contests_residual_votes >= 11 THEN all_contests_residual_vote_rate END AS all_contests_residual_vote_rate,
       writein_votes, n_contests, official_benchmark_votes, benchmark_eavs_turnout_tot,
       reconciliation_grade, cvr_vs_official_ratio, source_r2_key_count, is_suppressed
FROM protected
