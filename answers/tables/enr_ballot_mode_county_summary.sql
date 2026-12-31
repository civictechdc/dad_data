-- Election night and certified results rolled up by place, election, contest type, and voting method.
SELECT "Year", "State_Abbr", geo_code, coalesce(election_date, 'unknown') AS election_date,
       election_type, contest_category, vote_type_canonical, source_trust, county_fips_2022,
       geo_grain, canonical_geo_label, total_votes, n_contests, n_contests_all_methods, top_contest_votes,
       precincts_participating,
       precincts_reported, all_precincts_reported, source_r2_key_count
FROM silver_enr_ballot_mode_rollup
