-- Keep votes tied to a precinct separate from administrative votes. The latter have
-- no precinct polygon. Some geographic precincts also lack a usable population weight.
WITH results AS (
  SELECT r.*, CASE WHEN is_geographic_precinct IS NOT FALSE THEN votes_geographic_only ELSE 0.0 END AS votes,
         votes_non_geo_quarantined AS other_votes
  FROM precinct_results r
  JOIN precinct_quality q ON q."State_Abbr" = r."State_Abbr" AND q.status = 'PASS'
), precinct_votes AS (
  SELECT "Year", county_fips_2022 AS county, precinct, sum(votes) AS votes
  FROM results WHERE precinct <> '' AND is_geographic_precinct IS NOT FALSE
  GROUP BY "Year", county_fips_2022, precinct
), parts AS (
  -- Divide each precinct across all its districts before checking district coverage.
  SELECT d.*, v.votes,
         d.adults / sum(d.adults) OVER (PARTITION BY d."Year", d.congress, d.county_fips_2022, d.precinct) AS share
  FROM precinct_districts d
  LEFT JOIN precinct_votes v ON v."Year" = d."Year" AND v.county = d.county_fips_2022 AND v.precinct = d.precinct
), county_vap AS (
  -- Earlier direct maps reuse the 120th's blocks. Count each part once, including
  -- parts with no result, and credit its population only for a reported count.
  SELECT "Year", county_fips_2022 AS county,
         coalesce(sum(adults) FILTER (WHERE votes IS NOT NULL), 0.0) >= 0.95 * sum(adults) AS vap_complete
  FROM parts WHERE congress = 120
  GROUP BY "Year", county_fips_2022
  HAVING sum(adults) > 0
), mapped AS (
  SELECT p."Year", p.congress, p.cd_geoid, p.county_fips_2022 AS county,
         count(nullif(p.precinct, '')) AS precincts,
         count(CASE WHEN p.is_small AND p.precinct <> '' THEN 1 END) AS small_precincts,
         CAST(sum(CAST(p.share * p.votes AS DECIMAL(28, 12))) AS DOUBLE) AS votes,
         shared_race_list(min(p.race_vintage), max(p.race_vintage)) AS race_vintage
  FROM parts p
  GROUP BY p."Year", p.congress, p.cd_geoid, p.county_fips_2022
), county_counts AS (
  -- The direct maps all use the same 2020 blocks. Count each result once, even
  -- when a precinct straddles districts or its map is reused for another Congress.
  SELECT r."Year", r."State_Abbr", r.county_fips_2022 AS county,
         bool_and(r.other_votes IS NOT NULL) AS admin_complete,
         bool_and(r.votes IS NOT NULL) AS geo_complete,
         count(*) FILTER (WHERE r.is_geographic_precinct IS NOT FALSE) = 0
           OR count(r.votes) FILTER (WHERE r.is_geographic_precinct IS NOT FALSE) > 0 AS geo_present,
         sum(r.votes) AS votes, sum(r.other_votes) AS other_votes,
         coalesce(sum(CASE WHEN b.precinct IS NULL THEN r.votes END), 0.0) AS unmapped,
         count(DISTINCT r.precinct) AS precincts,
         count(DISTINCT CASE WHEN r.das_small_area_risk_flag THEN r.precinct END) AS small_precincts,
         shared_race_list(min(coalesce(r.race_taxonomy_vintage, 'not stated')), max(coalesce(r.race_taxonomy_vintage, 'not stated'))) AS race_vintage
  FROM results r
  LEFT JOIN (SELECT DISTINCT "Year", county_fips_2022, precinct FROM precinct_districts WHERE precinct <> '') b
    ON b."Year" = r."Year" AND b.county_fips_2022 = r.county_fips_2022 AND b.precinct = r.precinct
  GROUP BY r."Year", r."State_Abbr", r.county_fips_2022
), county_votes AS (
  -- Partial geographic reports need measured coverage. Without mapped adults,
  -- require every geographic count. Administrative counts must always be present.
  SELECT v.*, v.admin_complete AND v.geo_present AND coalesce(p.vap_complete, v.geo_complete) AS votes_covered
  FROM county_counts v
  LEFT JOIN county_vap p ON p."Year" = v."Year" AND p.county = v.county
), unlocated AS (
  -- Without even a county, no district in this state can claim a complete allocation.
  SELECT DISTINCT v."Year", v."State_Abbr", d.congress
  FROM county_counts v
  JOIN (SELECT DISTINCT "State_Abbr", congress FROM county_districts) d ON d."State_Abbr" = v."State_Abbr"
  LEFT ANTI JOIN county_districts c ON c.congress = d.congress AND c.county = v.county AND c."State_Abbr" = v."State_Abbr"
  WHERE v.votes > 0 OR v.other_votes > 0 OR NOT v.geo_complete OR NOT v.admin_complete
), county_map AS (
  -- Start with every Census county-district pair for each map in use. The
  -- precinct map can miss a whole side of a split or undercount its population.
  SELECT y."Year", c.congress, c.cd_geoid, c."State_Abbr", c.county, c.share, p.weight,
         coalesce(c.is_split, false) OR coalesce(p.is_split, false) AS is_split
  FROM (SELECT DISTINCT "Year", congress, "State_Abbr" FROM precinct_districts) y
  JOIN county_districts c ON c.congress = y.congress AND c."State_Abbr" = y."State_Abbr"
  LEFT JOIN precinct_county_districts p ON p."Year" = y."Year" AND p.congress = c.congress
    AND p.cd_geoid = c.cd_geoid AND p.county = c.county
), allocated AS (
  -- Only the two pools without usable precinct weights use the Census shares.
  -- In a split county either pool could lie wholly on either side.
  SELECT c."Year", c.congress, c.cd_geoid, c.weight, m.precincts, m.small_precincts,
         coalesce(m.votes, 0.0) AS mapped_votes,
         CASE WHEN c.is_split THEN c.share * v.unmapped ELSE v.unmapped END AS county_votes,
         CASE WHEN c.is_split THEN c.share * v.other_votes ELSE v.other_votes END AS other_votes,
         v.unmapped, v.other_votes AS other_max,
         CASE WHEN c.is_split THEN 0.0 ELSE v.unmapped END AS unmapped_min,
         CASE WHEN c.is_split THEN 0.0 ELSE v.other_votes END AS other_min,
         c.share IS NOT NULL AND v.votes_covered IS TRUE AND u.congress IS NULL AS covered,
         shared_race_list(m.race_vintage, v.race_vintage) AS race_vintage
  FROM county_map c
  LEFT JOIN mapped m ON m."Year" = c."Year" AND m.congress = c.congress AND m.cd_geoid = c.cd_geoid AND m.county = c.county
  LEFT JOIN county_votes v ON v."Year" = c."Year" AND v."State_Abbr" = c."State_Abbr" AND v.county = c.county
  LEFT JOIN unlocated u ON u."Year" = c."Year" AND u."State_Abbr" = c."State_Abbr" AND u.congress = c.congress
), direct AS (
  SELECT "Year", congress, cd_geoid, bool_and(covered) AS is_covered,
         'block_to_cd_direct' AS join_level, 'precinct_block_vap_nlcd_2020' AS weight_basis,
         CAST(sum(precincts) AS DOUBLE) AS precincts,
         CAST(sum(CAST(mapped_votes + county_votes AS DECIMAL(28, 12))) AS DOUBLE) AS votes,
         CAST(sum(CAST(other_votes AS DECIMAL(28, 12))) AS DOUBLE) AS other_votes,
         CASE WHEN count(weight) = count(*) THEN sum(weight) END AS adults,
         CAST(sum(small_precincts) AS DOUBLE) AS small_precincts,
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
         count(*) = min(t.counties) AND bool_and(NOT d.is_split AND d.share IS NOT NULL AND v.votes_covered AND u.congress IS NULL) AS is_covered,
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
