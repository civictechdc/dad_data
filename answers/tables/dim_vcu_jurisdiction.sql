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
), named AS (
  SELECT l.*, s.state_fips,
         l.geo_resolution IN ('municipality_single_county', 'multi_county', 'municipal_board') AS is_sub_county
  FROM listed l
  JOIN dim_state s ON s."State_Abbr" = l."State_Abbr"
)
SELECT n.canonical_geo_id, n."State_Abbr", n.name AS "Jurisdiction_Name", place_name(n.name) AS normalized_muni_name,
       CASE WHEN regexp_like(n.fips, '^\d{10}$') THEN n.fips
            WHEN regexp_like(n.canonical_geo_id, '^\d{10}$') THEN n.canonical_geo_id
            ELSE n.fips END AS fips_10_digit,
       CASE WHEN n.geo_resolution <> 'municipality_single_county' THEN NULL
            WHEN regexp_like(n.fips, '^\d{10}$') AND left(n.fips, 2) = n.state_fips AND left(n.fips, 5) <> '23099' AND right(n.fips, 5) <> '00000' THEN n.fips
            WHEN regexp_like(n.canonical_geo_id, '^\d{10}$') AND left(n.canonical_geo_id, 2) = n.state_fips
                 AND left(n.canonical_geo_id, 5) <> '23099' AND right(n.canonical_geo_id, 5) <> '00000' THEN n.canonical_geo_id
            END AS cousub_geoid_10,
       d.county_fips_2022, n.county_2020 AS county_fips_2020, n.geo_resolution,
       coalesce(n.kind, vcu_admin_grain(n."State_Abbr", n.name, n.geo_resolution)) AS vcu_admin_grain,
       n.geo_resolution = 'multi_county' AS is_multi_county_vcu, n.is_sub_county AS is_sub_county_vcu,
       n.years[1] AS first_eavs_year, n.years[-1] AS last_eavs_year, coalesce(array_to_string(n.years, ','), '') AS reporting_years_csv
FROM named n
LEFT JOIN dim_county_2022 d ON d.county_fips_2022 = n.county_2022
