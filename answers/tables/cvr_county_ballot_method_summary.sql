-- Ballot counts and shares by voting method from cast vote records, with small cells hidden.
SELECT "Year", "State_Abbr", geo_code, election_type, trust_lane, voting_method_group,
       county_fips_2022, ballots_cast, county_total_ballots, ballot_share, is_suppressed,
       suppression_reason
FROM silver_cvr_ballot_method_rollup
