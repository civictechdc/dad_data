-- County, city, and statewide ballot-record residual-vote summaries by trust lane.
SELECT "Year", "State_Abbr", geo_code, election_type, trust_lane, county_fips_2022, geo_grain,
       canonical_geo_label, election_label, source_trust, reconciled_vs_official,
       canonical_source_group, residual_reporting_mode, cvr_contest_scope, partial_cvr_coverage,
       partial_reason, top_contest_name, top_contest_ballots_evaluated, top_contest_residual_votes,
       top_contest_residual_vote_rate, all_contests_ballot_evaluations, all_contests_undervotes,
       all_contests_overvotes, all_contests_residual_votes, all_contests_residual_vote_rate,
       writein_votes, n_contests, official_benchmark_votes, benchmark_eavs_turnout_tot,
       reconciliation_grade, cvr_vs_official_ratio, source_r2_key_count
FROM silver_cvr_county_forensics_rollup
