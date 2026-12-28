-- Ballot records by congressional district. Each year counts once, in the Congress then elected,
-- or by state when no district list is on file.
WITH choices AS (
  SELECT "Year", "State_Abbr", congress,
         row_number() OVER (PARTITION BY "Year", "State_Abbr" ORDER BY CASE WHEN "Year" >= 2024 THEN -congress ELSE congress END) AS choice
  FROM (SELECT DISTINCT "Year", "State_Abbr" FROM ballot_records) y
  JOIN (SELECT DISTINCT "State_Abbr" AS state, congress FROM county_districts) d ON d.state = y."State_Abbr"
  WHERE congress = 118 OR (congress = 119 AND "Year" >= 2024) OR (congress = 120 AND "Year" >= 2026)
), districts AS (
  SELECT congress, cd_geoid, "State_Abbr", min(weight_basis) AS weight_basis, count(*) AS counties, count(*) FILTER (WHERE is_split) AS split_counties, sum(weight) AS weight,
         bool_or(is_whole_state) AS is_whole_state
  FROM county_districts
  GROUP BY congress, cd_geoid, "State_Abbr"
), parts AS (
  SELECT 1 AS list, d.congress, d.cd_geoid, 'county' AS grain, d.weight_basis, d.weight, d.is_split, d.share, r.*
  FROM ballot_records r
  JOIN county_districts d ON d.county = r.place
  WHERE r.kind = 'county'
  UNION ALL
  SELECT 2, d.congress, d.cd_geoid, 'precinct', 'direct_cd_city_scoped', 1.0, false, 1.0, r.*
  FROM ballot_records r
  JOIN districts d ON d.cd_geoid = r.place
  WHERE r.kind = 'district'
  UNION ALL
  SELECT 3, d.congress, d.cd_geoid, 'statewide_at_large', 'statewide_at_large', 1.0, false, 1.0, r.*
  FROM ballot_records r
  JOIN districts d ON d.is_whole_state AND d."State_Abbr" = r.place
  WHERE r.kind = 'state'
), chosen AS (
  SELECT p.*, min(p.list) OVER (PARTITION BY p."Year", p.congress, p.cd_geoid) AS first_list
  FROM parts p
  JOIN choices c ON c.choice = 1 AND c."Year" = p."Year" AND c."State_Abbr" = p."State_Abbr" AND c.congress = p.congress
), summed AS (
  -- Shares are added up as decimals, because a sum of doubles changes its last digits with the order they are added in.
  SELECT "Year", congress, cd_geoid, "State_Abbr", 'cvr_forensics_only' AS metric_name, 'cvr_only' AS aggregation_mode, min(first_list) AS first_list,
         first_value(grain ORDER BY list) AS grain, first_value(weight_basis ORDER BY list) AS weight_basis, max(CASE WHEN list > 1 THEN 1 ELSE 0 END) AS has_direct,
         count(*) FILTER (WHERE list = 1) AS counties, sum(weight) FILTER (WHERE list = 1) AS weight, sum(CASE WHEN is_split THEN 0.0 ELSE weight END) FILTER (WHERE list = 1) AS unsplit_weight,
         CAST(sum(CAST(share * ballots AS DECIMAL(28, 12))) AS DOUBLE) AS ballots, unless(bool_or(share * residual > 0 AND (under IS NULL OR over IS NULL)) IS TRUE, CAST(sum(CAST(share * under AS DECIMAL(28, 12))) AS DOUBLE)) AS under,
         unless(bool_or(share * residual > 0 AND (under IS NULL OR over IS NULL)) IS TRUE, CAST(sum(CAST(share * over AS DECIMAL(28, 12))) AS DOUBLE)) AS over,
         CAST(sum(CAST(share * residual AS DECIMAL(28, 12))) AS DOUBLE) AS residual, CAST(sum(CAST(share * ranked_ballots AS DECIMAL(28, 12))) AS DOUBLE) AS ranked_ballots, CAST(sum(CAST(share * exhausted AS DECIMAL(28, 12))) AS DOUBLE) AS exhausted,
         array_sort(array_distinct(flatten(array_agg(sources)))) AS sources,
         array_sort(array_distinct(flatten(array_agg(scopes)))) AS scopes
  FROM chosen
  WHERE list < 3 OR first_list = 3
  GROUP BY "Year", congress, cd_geoid, "State_Abbr"
), placed AS (
  SELECT s.*, CASE WHEN first_list = 1 THEN d.counties ELSE 1 END AS n_counties_total,
         CASE WHEN first_list = 1 THEN d.split_counties ELSE 0 END AS n_split_counties,
         CASE WHEN first_list > 1 THEN 1.0 WHEN d.weight > 0 THEN least(s.unsplit_weight / d.weight, 1.0) ELSE 0.0 END AS exact_share,
         CASE WHEN has_direct = 1 THEN 1.0 WHEN d.weight > 0 THEN least(s.weight / d.weight, 1.0) ELSE 0.0 END AS covered
  FROM summed s
  JOIN districts d ON d.congress = s.congress AND d.cd_geoid = s.cd_geoid AND d."State_Abbr" = s."State_Abbr"
), by_state AS (
  SELECT "Year", 0 AS congress, CASE r."State_Abbr" WHEN 'DC' THEN '1198' ELSE min(s.state_fips) || '00' END AS cd_geoid, r."State_Abbr",
         'cvr_state_summary' AS metric_name, 'state_fallback' AS mode, sum(ballots) AS ballots,
         unless(bool_or(residual > 0 AND (under IS NULL OR over IS NULL)) IS TRUE, sum(under)) AS under,
         unless(bool_or(residual > 0 AND (under IS NULL OR over IS NULL)) IS TRUE, sum(over)) AS over,
         sum(residual) AS residual, sum(ranked_ballots) AS ranked_ballots, sum(exhausted) AS exhausted, array_sort(array_distinct(flatten(array_agg(sources)))) AS sources,
         array_sort(array_distinct(flatten(array_agg(scopes)))) AS scopes
  FROM ballot_records r
  JOIN dim_state s ON s."State_Abbr" = r."State_Abbr"
  WHERE NOT EXISTS (SELECT 1 FROM placed) AND NOT EXISTS (SELECT 1 FROM district_rates)
  GROUP BY "Year", r."State_Abbr"
), rows AS (
  SELECT "Year", congress, cd_geoid, metric_name, aggregation_mode, weight_basis, n_counties_total, n_counties_total - n_split_counties AS n_unsplit_counties,
         n_split_counties, exact_share, n_split_counties > 0 AS has_split_counties, first_list = 1 AND (exact_share < 0.5 OR counties < n_counties_total) AS requires_manski_bounds,
         grain AS cd_aggregation_grain, covered, ballots, under, over, residual, ranked_ballots, exhausted, sources, scopes
  FROM placed
  UNION ALL
  SELECT "Year", congress, cd_geoid, metric_name, mode, mode AS basis, NULL, NULL, NULL, NULL, false AS has_split, false AS requires, mode AS grain, 1.0, ballots, under, over, residual, ranked_ballots, exhausted, sources, scopes
  FROM by_state
), checked AS (
  SELECT *, (under IS NULL) <> (over IS NULL) OR (residual > 0 AND under = 0 AND over = 0) IS TRUE OR (abs(under + over - residual) > 1e-4) IS TRUE
              OR (residual > 0 AND array_has_any(sources, make_array('ga_cvr', 'clark_nv_cvr', 'nyc_ed_cvr'))) IS TRUE AS is_mixed
  FROM rows
)
SELECT "Year", congress, cd_geoid, metric_name, aggregation_mode, weight_basis, n_counties_total, n_unsplit_counties, n_split_counties, exact_share,
       has_split_counties, requires_manski_bounds, cd_aggregation_grain, covered AS cvr_observed_vap_share, ballots AS cvr_ballot_contest_evaluations,
       unless(is_mixed, under) AS cvr_undervotes, unless(is_mixed, over) AS cvr_overvotes, residual AS cvr_residual_votes,
       CASE WHEN covered >= 0.5 AND ballots >= 100 THEN share(residual, ballots) END AS cvr_residual_vote_rate,
       ranked_ballots AS cvr_rcv_ballots_cast, exhausted AS cvr_rcv_exhausted_ballots, share(exhausted, ranked_ballots) AS cvr_rcv_exhaustion_rate,
       array_to_string(sources, ';') AS cvr_sources,
       CASE WHEN cardinality(scopes) > 1 THEN 'mixed' WHEN array_has(scopes, 'top_federal_only') THEN 'top_federal_only' ELSE 'all_contests' END AS cvr_contest_scope
FROM checked
