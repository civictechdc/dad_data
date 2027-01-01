-- Every pairing of a county's 2020 code with its 2022 code.
WITH named AS (
  SELECT county_fips_2020, county_fips_2022 FROM historical_places
  UNION SELECT county_fips_2020, county_fips_2022 FROM eavs_geo_bridge
), listed AS (
  SELECT county_fips_2022 AS code FROM county_cvap
  UNION SELECT county_fips_2022 FROM usda_rucc
  UNION SELECT county_fips_2022 FROM usda_uic
  UNION SELECT county_fips_2022 FROM county_district_people
)
SELECT county_fips_2020, county_fips_2022 FROM named
WHERE length(county_fips_2020) = 5 AND length(county_fips_2022) = 5
  AND county_fips_2020 NOT LIKE '09%' AND county_fips_2022 NOT LIKE '09%'
  AND county_fips_2020 <> '02261' AND county_fips_2022 <> '02261'
UNION
-- Only the full town crosswalk establishes which legacy counties overlap each region.
SELECT left(legacy_cousub_fips, 5), planning_region_fips FROM ct_towns
UNION
SELECT code AS county_fips_2020, code AS county_fips_2022
FROM listed
WHERE left(code, 2) <> '09' AND code <> '02261'
