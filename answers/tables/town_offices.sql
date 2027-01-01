-- One row per town or city office and year, with its survey totals. An office listed twice in a
-- year, once without its numbers, is counted once.
WITH rows AS (
  SELECT j.* REPLACE (
           unless(j.registration_conflict, j.regist_tot) AS regist_tot,
           unless(j.registration_conflict, j.regist_actv) AS regist_actv),
         code(j.geo_resolution) AS resolution,
         row_number() OVER (PARTITION BY j."Year", j."State_Abbr", j.canonical_geo_id
                            ORDER BY reported(unless(j.registration_conflict, j.regist_tot)) IS NULL, j.eavs_row_id) AS choice
  FROM jurisdictions j
  WHERE code(j.geo_resolution) IN ('municipality_single_county', 'multi_county', 'municipal_board')
    AND j.canonical_geo_id IS NOT NULL
), offices AS (
  SELECT "Year", "State_Abbr", canonical_geo_id,
         first_value(eavs_row_id ORDER BY choice) AS eavs_row_id,
         first_value("Jurisdiction_Name" ORDER BY choice) FILTER (WHERE "Jurisdiction_Name" IS NOT NULL) AS "Jurisdiction_Name",
         first_value("FIPSCode" ORDER BY choice) FILTER (WHERE "FIPSCode" IS NOT NULL) AS fips,
         first_value(county_fips_2022 ORDER BY choice) FILTER (WHERE county_fips_2022 IS NOT NULL) AS county_2022,
         first_value(county_fips_2020 ORDER BY choice) FILTER (WHERE county_fips_2020 IS NOT NULL) AS county_2020,
         first_value(resolution ORDER BY choice) AS geo_resolution,
         {each number in timeseries: sum(unless(regexp_like('$c', wrong_row), reported($c))) AS eavs_$c}
  FROM rows
  GROUP BY "Year", "State_Abbr", canonical_geo_id
)
SELECT * EXCEPT (fips, county_2022, county_2020),
       CASE WHEN geo_resolution <> 'multi_county' THEN county_2022 END AS county_fips_2022,
       CASE WHEN geo_resolution <> 'multi_county' THEN county_2020 END AS county_fips_2020,
       county_2022 AS primary_county_fips,
       office_fips(canonical_geo_id, fips) AS fips_10_digit
FROM offices
