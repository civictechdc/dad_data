-- Ballot records by congressional district. Each year counts once, in the Congress then elected,
-- or by state when no district list is on file.
WITH records AS (
  SELECT CASE kind WHEN 'county' THEN 1 WHEN 'district' THEN 2 WHEN 'state' THEN 3 END AS list, r.*
  FROM ballot_records r
), choices AS (
  SELECT "Year", "State_Abbr", congress,
         row_number() OVER (PARTITION BY "Year", "State_Abbr" ORDER BY CASE WHEN "Year" >= 2024 THEN -congress ELSE congress END) AS choice
  FROM (SELECT DISTINCT "Year", "State_Abbr" FROM ballot_records) y
  JOIN (SELECT DISTINCT "State_Abbr" AS state, congress FROM county_districts) d ON d.state = y."State_Abbr"
  WHERE congress = 118 OR (congress = 119 AND "Year" >= 2024) OR (congress = 120 AND "Year" >= 2026)
), districts AS (
  SELECT congress, cd_geoid, "State_Abbr", count(*) AS counties, count(*) FILTER (WHERE is_split) AS split_counties, sum(weight) AS weight,
         bool_or(is_whole_state) AS is_whole_state
  FROM county_districts
  GROUP BY congress, cd_geoid, "State_Abbr"
), parts AS (
  SELECT d.congress, d.cd_geoid, 'county' AS grain, d.weight_basis, d.weight, d.is_split, d.share, r.*
  FROM records r
  JOIN county_districts d ON d.county = r.place AND d."State_Abbr" = r."State_Abbr"
  WHERE r.kind = 'county'
  UNION ALL
  SELECT d.congress, d.cd_geoid, 'precinct', 'direct_cd_city_scoped', 1.0, false, 1.0, r.*
  FROM records r
  JOIN districts d ON d.cd_geoid = r.place AND d."State_Abbr" = r."State_Abbr"
  WHERE r.kind = 'district'
  UNION ALL
  SELECT d.congress, d.cd_geoid, 'statewide_at_large', 'statewide_at_large', 1.0, false, 1.0, r.*
  FROM records r
  JOIN districts d ON d.is_whole_state AND d."State_Abbr" = r.place
  WHERE r.kind = 'state'
), candidates AS (
  SELECT p.*
  FROM parts p
  JOIN choices c ON c.choice = 1 AND c."Year" = p."Year" AND c."State_Abbr" = p."State_Abbr" AND c.congress = p.congress
  UNION ALL
  -- Apply the same precedence to the state summary when no district map is available.
  SELECT 0, CASE WHEN r."State_Abbr" IN ('DC', 'AS', 'GU', 'MP', 'PR', 'VI') THEN s.state_fips || '98' ELSE s.state_fips || '00' END,
         'state_fallback', 'state_fallback', 1.0, false, 1.0, r.*
  FROM records r
  JOIN dim_state s ON s."State_Abbr" = r."State_Abbr"
  WHERE NOT EXISTS (SELECT 1 FROM county_districts) AND NOT EXISTS (SELECT 1 FROM district_rates)
), priorities AS (
  -- Ranked-only records have no general ballots. They cannot displace a general count
  -- or fill gaps in its coverage. Choose one reporting level for each set of measures.
  SELECT *, coalesce(min(CASE WHEN ballots IS NOT NULL THEN list END) OVER cd, min(list) OVER cd) AS first_list,
         min(CASE WHEN ranked_ballots IS NOT NULL THEN list END) OVER cd AS ranked_list
  FROM candidates
  WINDOW cd AS (PARTITION BY "Year", congress, cd_geoid)
), chosen AS (
  SELECT *, CASE WHEN list = first_list THEN share END AS general_share,
         CASE WHEN list = ranked_list THEN share END AS ranked_share
  FROM priorities
  WHERE list = first_list OR (list = ranked_list AND ranked_ballots IS NOT NULL)
), summed AS (
  -- Sum decimal allocations so input order cannot change the last digits.
  SELECT "Year", congress, cd_geoid, "State_Abbr", first_list,
         min(grain) FILTER (WHERE list = first_list) AS grain,
         min(weight_basis) FILTER (WHERE list = first_list) AS weight_basis,
         count(ballots) FILTER (WHERE list = 1) AS counties,
         sum(weight) FILTER (WHERE list = 1 AND ballots IS NOT NULL) AS weight,
         sum(CASE WHEN is_split THEN 0.0 ELSE weight END) FILTER (WHERE list = 1 AND ballots IS NOT NULL) AS unsplit_weight,
         CAST(sum(CAST(general_share * ballots AS DECIMAL(28, 12))) AS DOUBLE) AS ballots,
         CAST(sum(CAST(general_share * under AS DECIMAL(28, 12))) AS DOUBLE) AS under,
         CAST(sum(CAST(general_share * over AS DECIMAL(28, 12))) AS DOUBLE) AS over,
         bool_or(general_share * residual > 0 AND (under IS NULL OR over IS NULL)) IS TRUE AS combined,
         bool_or(general_share > 0 AND has_hidden_overvotes) IS TRUE AS has_hidden_overvotes,
         unless(bool_or(general_share > 0 AND has_hidden_overvotes AND residual IS NULL) IS TRUE,
                CAST(sum(CAST(general_share * residual AS DECIMAL(28, 12))) AS DOUBLE)) AS residual,
         CAST(sum(CAST(ranked_share * ranked_ballots AS DECIMAL(28, 12))) AS DOUBLE) AS ranked_ballots,
         CAST(sum(CAST(ranked_share * exhausted AS DECIMAL(28, 12))) AS DOUBLE) AS exhausted,
         array_sort(array_distinct(flatten(array_agg(sources)))) AS sources,
         array_distinct(flatten(array_agg(scopes) FILTER (WHERE list = first_list AND ballots IS NOT NULL))) AS scopes
  FROM chosen
  GROUP BY "Year", congress, cd_geoid, "State_Abbr", first_list
), placed AS (
  SELECT s.*,
         CASE WHEN s.congress = 0 THEN NULL WHEN first_list = 1 THEN d.counties ELSE 1 END AS n_counties_total,
         CASE WHEN s.congress = 0 THEN NULL WHEN first_list = 1 THEN d.split_counties ELSE 0 END AS n_split_counties,
         CASE WHEN s.congress = 0 THEN NULL WHEN first_list > 1 THEN 1.0
              WHEN d.weight > 0 THEN least(coalesce(s.unsplit_weight, 0.0) / d.weight, 1.0) ELSE 0.0 END AS exact_share,
         CASE WHEN s.congress = 0 OR first_list > 1 THEN 1.0
              WHEN d.weight > 0 THEN least(coalesce(s.weight, 0.0) / d.weight, 1.0) ELSE 0.0 END AS covered
  FROM summed s
  LEFT JOIN districts d ON d.congress = s.congress AND d.cd_geoid = s.cd_geoid AND d."State_Abbr" = s."State_Abbr"
), checked AS (
  SELECT *, has_hidden_overvotes OR combined OR (under IS NULL) <> (over IS NULL) OR (residual > 0 AND under = 0 AND over = 0) IS TRUE OR (abs(under + over - residual) > 1e-4) IS TRUE
              OR (residual > 0 AND array_has_any(sources, make_array('ga_cvr', 'clark_nv_cvr', 'nyc_ed_cvr'))) IS TRUE AS is_mixed
  FROM placed
)
SELECT "Year", congress, cd_geoid,
       CASE WHEN congress = 0 THEN 'cvr_state_summary' ELSE 'cvr_forensics_only' END AS metric_name,
       CASE WHEN congress = 0 THEN 'state_fallback' ELSE 'cvr_only' END AS aggregation_mode,
       weight_basis, n_counties_total, n_counties_total - n_split_counties AS n_unsplit_counties, n_split_counties, exact_share,
       congress <> 0 AND n_split_counties > 0 AS has_split_counties,
       congress <> 0 AND first_list = 1 AND (exact_share < 0.5 OR counties < n_counties_total) AS requires_manski_bounds,
       grain AS cd_aggregation_grain, covered AS cvr_observed_vap_share, ballots AS cvr_ballot_contest_evaluations,
       unless(is_mixed, under) AS cvr_undervotes, unless(is_mixed, over) AS cvr_overvotes, residual AS cvr_residual_votes,
       CASE WHEN covered >= 0.5 AND ballots >= 100 THEN share(residual, ballots) END AS cvr_residual_vote_rate,
       ranked_ballots AS cvr_rcv_ballots_cast, exhausted AS cvr_rcv_exhausted_ballots, share(exhausted, ranked_ballots) AS cvr_rcv_exhaustion_rate,
       array_to_string(sources, ';') AS cvr_sources,
       CASE WHEN cardinality(scopes) > 1 THEN 'mixed' WHEN array_has(scopes, 'top_federal_only') THEN 'top_federal_only' ELSE 'all_contests' END AS cvr_contest_scope,
       has_hidden_overvotes
FROM checked
