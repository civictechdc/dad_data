-- Every office that reports to the survey, with its latest name and county. Michigan's towns and
-- Connecticut's towns are added where the survey itself doesn't list them.
WITH offices AS (
  SELECT canonical_geo_id,
         first_value(j."State_Abbr" ORDER BY "Year" DESC, eavs_row_id DESC) AS "State_Abbr",
         first_value("Jurisdiction_Name" ORDER BY "Year" DESC, eavs_row_id DESC) FILTER (WHERE "Jurisdiction_Name" IS NOT NULL) AS name,
         first_value("FIPSCode" ORDER BY "Year" DESC, eavs_row_id DESC) FILTER (WHERE "FIPSCode" IS NOT NULL) AS fips,
         first_value(county_fips_2022 ORDER BY "Year" DESC, eavs_row_id DESC) FILTER (WHERE county_fips_2022 IS NOT NULL) AS county_2022,
         first_value(county_fips_2020 ORDER BY "Year" DESC, eavs_row_id DESC) FILTER (WHERE county_fips_2020 IS NOT NULL) AS county_2020,
         coalesce(first_value(code(geo_resolution) ORDER BY "Year" DESC, eavs_row_id DESC), 'unmapped') AS geo_resolution,
         array_sort(array_agg(DISTINCT "Year")) AS years
  FROM jurisdictions j
  WHERE canonical_geo_id IS NOT NULL
  GROUP BY canonical_geo_id
), connecticut AS (
  SELECT lpad(legacy_cousub_fips, 10, '0') AS id, upper(town_name) || ' TOWN' AS name,
         left(lpad(legacy_cousub_fips, 10, '0'), 5) AS county_2020, planning_region_fips AS county_2022
  FROM ct_towns
), listed AS (
  SELECT o.canonical_geo_id, o."State_Abbr", coalesce(o.name, c.name) AS name, coalesce(o.fips, c.id) AS fips,
         CASE WHEN geo_resolution NOT IN ('multi_county', 'statewide', 'territory_statewide') THEN coalesce(o.county_2022, c.county_2022) END AS county_2022,
         CASE WHEN geo_resolution NOT IN ('multi_county', 'statewide', 'territory_statewide') THEN coalesce(o.county_2020, c.county_2020) END AS county_2020,
         o.geo_resolution, o.years, CAST(NULL AS VARCHAR) AS kind
  FROM offices o
  LEFT JOIN connecticut c ON c.id = o.canonical_geo_id AND o."State_Abbr" = 'CT'
  UNION ALL
  SELECT id, 'CT', name, id AS fips, county_2022, county_2020, 'municipality_single_county', NULL, 'town'
  FROM connecticut
  WHERE NOT EXISTS (
    SELECT 1 FROM offices
    WHERE "State_Abbr" = 'CT' AND geo_resolution IN ('municipality_single_county', 'multi_county', 'municipal_board')
  )
  UNION ALL
  SELECT 'MI_COA_MI-' || place_id, 'MI', max(place_name), NULL, max(county_fips_2022), max(county_fips_2022), 'municipality_single_county', NULL,
         max(place_type)
  FROM mi_spending
  WHERE place_type <> 'county'
  GROUP BY place_id
), census AS (
  -- The Census Bureau's name says what a place is, such as "Portland city". Some of its codes have changed, so a name that
  -- only one place in the county has counts too.
  SELECT place_id AS code, NULL AS county, NULL AS key, place_name FROM census_places
  UNION ALL
  SELECT NULL, left(place_id, 5), place_key, min(place_name) FROM census_places
  WHERE length(place_id) = 10 AND place_key <> ''
  GROUP BY left(place_id, 5), place_key
  HAVING count(*) = 1
), named AS (
  SELECT l.*, s.state_fips, office_fips(l.canonical_geo_id, l.fips) AS office_code,
         l.geo_resolution IN ('municipality_single_county', 'multi_county', 'municipal_board') AS is_sub_county
  FROM listed l
  JOIN dim_state s ON s."State_Abbr" = l."State_Abbr"
)
SELECT n.canonical_geo_id, n."State_Abbr", n.name AS "Jurisdiction_Name", place_name(n.name) AS normalized_muni_name,
       n.office_code AS fips_10_digit,
       CASE WHEN n.geo_resolution = 'municipality_single_county' AND left(n.office_code, 2) = n.state_fips
                 AND left(n.office_code, 5) <> '23099' AND right(n.office_code, 5) <> '00000'
            THEN n.office_code END AS cousub_geoid_10,
       d.county_fips_2022, n.county_2020 AS county_fips_2020, n.geo_resolution,
       coalesce(n.kind, vcu_admin_grain(n."State_Abbr", n.name, n.geo_resolution, coalesce(
         a.place_name, b.place_name,
         CASE n.office_code WHEN '5000724400' THEN 'Essex Junction city' END  -- a city since July 1, 2022, after the Census Bureau's list
       ))) AS vcu_admin_grain,
       n.geo_resolution = 'multi_county' AS is_multi_county_vcu, n.is_sub_county AS is_sub_county_vcu,
       n.years[1] AS first_eavs_year, n.years[-1] AS last_eavs_year, nullif(array_to_string(n.years, ','), '') AS reporting_years_csv
FROM named n
LEFT JOIN dim_county_2022 d ON d.county_fips_2022 = n.county_2022
LEFT JOIN census a ON a.code = n.office_code
LEFT JOIN census b ON b.county = n.county_2020 AND b.key = place_key(regexp_replace(n.name, '\s+-\s+.*$', ''))
