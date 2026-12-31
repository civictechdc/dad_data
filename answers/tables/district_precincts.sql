-- Keep votes tied to a precinct separate from administrative votes. The latter have
-- no precinct polygon. Some geographic precincts also lack a usable population weight.
WITH results AS (
  SELECT r.*, CASE WHEN is_geographic_precinct IS NOT FALSE THEN votes_geographic_only ELSE 0.0 END AS votes,
         votes_non_geo_quarantined AS other_votes
  FROM precinct_results r
  JOIN precinct_quality q ON q."State_Abbr" = r."State_Abbr" AND q.status = 'PASS'
), precinct_votes AS (
  SELECT "Year", county_fips_2022 AS county, precinct, sum(votes) AS votes
  FROM results WHERE precinct <> ''
  GROUP BY "Year", county_fips_2022, precinct
), parts AS (
  -- Divide each precinct across all its districts before checking district coverage.
  SELECT d.*, d.adults / sum(d.adults) OVER (PARTITION BY d."Year", d.congress, d.county_fips_2022, d.precinct) AS share
  FROM precinct_districts d
), mapped AS (
  SELECT p."Year", p.congress, p.cd_geoid, p.county_fips_2022 AS county,
         count(nullif(p.precinct, '')) AS precincts,
         count(CASE WHEN p.is_small AND p.precinct <> '' THEN 1 END) AS small_precincts,
         CAST(sum(CAST(p.share * v.votes AS DECIMAL(28, 12))) AS DOUBLE) AS votes,
         shared_race_list(min(p.race_vintage), max(p.race_vintage)) AS race_vintage
  FROM parts p
  LEFT JOIN precinct_votes v ON v."Year" = p."Year" AND v.county = p.county_fips_2022 AND v.precinct = p.precinct
  GROUP BY p."Year", p.congress, p.cd_geoid, p.county_fips_2022
), county_votes AS (
  -- The direct maps all use the same 2020 blocks. Count each result once, even
  -- when a precinct straddles districts or its map is reused for another Congress.
  SELECT r."Year", r."State_Abbr", r.county_fips_2022 AS county,
         sum(r.votes) AS votes, sum(r.other_votes) AS other_votes,
         sum(CASE WHEN b.precinct IS NULL THEN r.votes ELSE 0.0 END) AS unmapped,
         count(DISTINCT r.precinct) AS precincts,
         count(DISTINCT CASE WHEN r.das_small_area_risk_flag THEN r.precinct END) AS small_precincts,
         shared_race_list(min(coalesce(r.race_taxonomy_vintage, 'not stated')), max(coalesce(r.race_taxonomy_vintage, 'not stated'))) AS race_vintage
  FROM results r
  LEFT JOIN (SELECT DISTINCT "Year", county_fips_2022, precinct FROM precinct_districts WHERE precinct <> '') b
    ON b."Year" = r."Year" AND b.county_fips_2022 = r.county_fips_2022 AND b.precinct = r.precinct
  GROUP BY r."Year", r."State_Abbr", r.county_fips_2022
), unlocated AS (
  -- Without even a county, no district in this state can claim a complete allocation.
  SELECT DISTINCT v."Year", v."State_Abbr", d.congress
  FROM county_votes v
  JOIN (SELECT DISTINCT "State_Abbr", congress FROM county_districts) d ON d."State_Abbr" = v."State_Abbr"
  LEFT ANTI JOIN county_districts c ON c.congress = d.congress AND c.county = v.county AND c."State_Abbr" = v."State_Abbr"
  WHERE v.votes > 0 OR v.other_votes > 0
), allocated AS (
  -- Use each county's district shares only for the two pools without usable
  -- precinct weights. In a split county either pool could lie wholly on either side.
  SELECT p."Year", p.congress, p.cd_geoid, p.weight, m.precincts, m.small_precincts,
         coalesce(m.votes, 0.0) AS mapped_votes, p.share * v.unmapped AS county_votes,
         p.share * v.other_votes AS other_votes, v.unmapped, v.other_votes AS other_max,
         CASE WHEN p.is_split THEN 0.0 ELSE v.unmapped END AS unmapped_min,
         CASE WHEN p.is_split THEN 0.0 ELSE v.other_votes END AS other_min,
         v.votes IS NOT NULL AND v.other_votes IS NOT NULL AND u.congress IS NULL AS covered,
         shared_race_list(m.race_vintage, v.race_vintage) AS race_vintage
  FROM precinct_county_districts p
  JOIN mapped m ON m."Year" = p."Year" AND m.congress = p.congress AND m.cd_geoid = p.cd_geoid AND m.county = p.county
  LEFT JOIN county_votes v ON v."Year" = p."Year" AND v.county = p.county
  LEFT JOIN unlocated u ON u."Year" = p."Year" AND u."State_Abbr" = v."State_Abbr" AND u.congress = p.congress
  WHERE p.is_complete
), direct AS (
  SELECT "Year", congress, cd_geoid, bool_and(covered) AS is_covered,
         'block_to_cd_direct' AS join_level, 'precinct_block_vap_nlcd_2020' AS weight_basis,
         CAST(sum(precincts) AS DOUBLE) AS precincts,
         CAST(sum(CAST(mapped_votes + county_votes AS DECIMAL(28, 12))) AS DOUBLE) AS votes,
         CAST(sum(CAST(other_votes AS DECIMAL(28, 12))) AS DOUBLE) AS other_votes,
         sum(weight) AS adults, CAST(sum(small_precincts) AS DOUBLE) AS small_precincts,
         shared_race_list(min(race_vintage), max(race_vintage)) AS race_vintage,
         CAST(sum(CAST(county_votes AS DECIMAL(28, 12))) AS DOUBLE) AS county_allocated,
         -- Accumulate the bounds at the same precision as the estimates. With
         -- no uncertain votes, all three shares must be identical.
         CAST(sum(CAST(mapped_votes + unmapped_min AS DECIMAL(28, 12))) AS DOUBLE) AS geo_min,
         CAST(sum(CAST(mapped_votes + unmapped AS DECIMAL(28, 12))) AS DOUBLE) AS geo_max,
         CAST(sum(CAST(other_min AS DECIMAL(28, 12))) AS DOUBLE) AS other_min,
         CAST(sum(CAST(other_max AS DECIMAL(28, 12))) AS DOUBLE) AS other_max
  FROM allocated
  GROUP BY "Year", congress, cd_geoid
), county_adults AS (
  SELECT "Year", county_fips_2022 AS county, sum(adults) AS adults, shared_race_list(min(race_vintage), max(race_vintage)) AS race_vintage
  FROM precinct_areas WHERE county_fips_2022 <> '' GROUP BY "Year", county_fips_2022
), summed AS (
  -- Without direct weights, totals are valid only for complete, whole counties.
  SELECT v."Year", d.congress, d.cd_geoid,
         count(*) = min(t.counties) AND bool_and(NOT d.is_split AND v.votes IS NOT NULL AND v.other_votes IS NOT NULL AND u.congress IS NULL) AS is_covered,
         'county_exact_cd_only' AS join_level, min(d.weight_basis) AS weight_basis,
         CAST(sum(v.precincts) AS DOUBLE) AS precincts, sum(v.votes) AS votes, sum(v.other_votes) AS other_votes,
         sum(a.adults) AS adults, CAST(sum(v.small_precincts) AS DOUBLE) AS small_precincts,
         shared_race_list(shared_race_list(min(v.race_vintage), max(v.race_vintage)), shared_race_list(min(a.race_vintage), max(a.race_vintage))) AS race_vintage,
         sum(v.votes) AS county_allocated, sum(v.votes) AS geo_min, sum(v.votes) AS geo_max,
         sum(v.other_votes) AS other_min, sum(v.other_votes) AS other_max
  FROM county_districts d
  JOIN county_votes v ON v.county = d.county AND v."State_Abbr" = d."State_Abbr"
  LEFT JOIN county_adults a ON a."Year" = v."Year" AND a.county = v.county
  LEFT JOIN unlocated u ON u."Year" = v."Year" AND u."State_Abbr" = v."State_Abbr" AND u.congress = d.congress
  JOIN (SELECT congress, cd_geoid, count(*) AS counties FROM county_districts GROUP BY congress, cd_geoid) t
    ON t.congress = d.congress AND t.cd_geoid = d.cd_geoid
  GROUP BY v."Year", d.congress, d.cd_geoid
)
SELECT * FROM direct
UNION ALL
SELECT s.* FROM summed s
LEFT ANTI JOIN direct d ON d."Year" = s."Year" AND d.congress = s.congress AND d.cd_geoid = s.cd_geoid
