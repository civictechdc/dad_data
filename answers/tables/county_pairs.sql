-- Every pairing of a county's 2020 code with its 2022 code.
WITH named AS (
  SELECT county_fips_2020, county_fips_2022 FROM historical_places
  UNION SELECT county_fips_2020, county_fips_2022 FROM eavs_geo_bridge
  UNION SELECT left(legacy_cousub_fips, 5), planning_region_fips FROM ct_towns
), listed AS (
  SELECT county_fips_2022 AS code FROM county_cvap
  UNION SELECT county_fips_2022 FROM usda_rucc
  UNION SELECT county_fips_2022 FROM usda_uic
  UNION SELECT county_fips_2022 FROM county_to_cd_vap_weights
)
SELECT county_fips_2020, county_fips_2022 FROM named
WHERE length(county_fips_2020) = 5 AND length(county_fips_2022) = 5
UNION
SELECT code AS county_fips_2020, code AS county_fips_2022
FROM listed
WHERE left(code, 2) <> '09'
