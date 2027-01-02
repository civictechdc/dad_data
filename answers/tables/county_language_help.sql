-- Section 203 language help by county and year, and how much of the county it reaches.
WITH offices AS (
  SELECT eavs_row_id, max(determination_year) AS determination_year, array_agg(level) FILTER (WHERE level IS NOT NULL) AS levels
  FROM language_coverage
  GROUP BY eavs_row_id
), placed AS (
  -- A Wisconsin city in two counties counts in each, by the share of its people who live there.
  SELECT j."Year", j."State_Abbr", coalesce(w.county_fips_2022, j.county_fips_2022) AS county_fips_2022,
         j.eavs_row_id, j.regist_tot * coalesce(w.share_of_people, 1.0) AS voters
  FROM jurisdictions j
  LEFT JOIN split_cities w ON w.place_id = j.canonical_geo_id
), counties AS (
  SELECT p."Year", p."State_Abbr", p.county_fips_2022, max(o.determination_year) AS determination_year,
         bool_or(array_has(o.levels, 'county')) IS TRUE AS is_county,
         bool_or(array_has(o.levels, 'partial_county_mcd')) IS TRUE AS is_named_towns,
         count(o.levels) AS covered_offices,
         share(sum(p.voters) FILTER (WHERE o.levels IS NOT NULL AND p.voters >= 0), sum(p.voters) FILTER (WHERE p.voters >= 0)) AS covered_share
  FROM placed p
  JOIN offices o ON o.eavs_row_id = p.eavs_row_id
  WHERE p.county_fips_2022 IS NOT NULL
  GROUP BY p."Year", p."State_Abbr", p.county_fips_2022
), languages AS (
  SELECT p."Year", p."State_Abbr", p.county_fips_2022, count(DISTINCT l.language) AS languages,
         array_to_string(array_sort(array_agg(DISTINCT l.language) FILTER (WHERE l.language IS NOT NULL)), '; ') AS names,
         count(DISTINCT l.name) FILTER (WHERE l.level = 'partial_county_mcd') AS named_towns,
         array_to_string(array_sort(array_agg(DISTINCT l.name) FILTER (WHERE l.level <> 'county')), '; ') AS places
  FROM placed p
  JOIN language_coverage l ON l.eavs_row_id = p.eavs_row_id
  GROUP BY p."Year", p."State_Abbr", p.county_fips_2022
)
SELECT c."Year", c."State_Abbr", c.county_fips_2022, c.determination_year AS vra_sec203_determination_year,
       l.languages > 0 AS vra_sec203_covered, l.languages AS vra_sec203_language_count,
       l.names AS vra_sec203_languages,
       CASE WHEN l.languages = 0 THEN 'none' WHEN c.is_county THEN 'county' ELSE 'mcd_subset' END AS vra_sec203_scope,
       CASE WHEN NOT c.is_county THEN l.places END AS vra_sec203_covered_places,
       CASE WHEN l.languages = 0 OR c.is_county THEN 0
            WHEN c.is_named_towns THEN greatest(l.named_towns, 1) ELSE c.covered_offices END AS vra_sec203_covered_mcd_count,
       CASE WHEN l.languages = 0 THEN 0.0 WHEN c.is_county THEN 1.0
            WHEN NOT c.is_named_towns THEN c.covered_share END AS vra_sec203_covered_vap_share
FROM counties c
JOIN languages l ON l."Year" = c."Year" AND l."State_Abbr" = c."State_Abbr" AND l.county_fips_2022 = c.county_fips_2022
