-- The place of each office in the survey. A line in `survey_listed_places` decides first. Wisconsin's towns are read from
-- their names, since the survey has only half of their code. Every other office has its code: ten digits, with five zeros at
-- the end for a whole county.
WITH named AS (
  SELECT office.eavs_row_id, office."Year", office."State_Abbr", office."FIPSCode",
         -- Shannon County became Oglala Lakota in 2015. Match the historical override
         -- by legacy code even if the office label differs. Preserve the filed code.
         CASE WHEN office."State_Abbr" = 'SD' AND office."Year" BETWEEN 2004 AND 2014
                   AND office."FIPSCode" IN ('46113', '4611300000') THEN 'SHANNON COUNTY'
              ELSE upper(office."Jurisdiction_Name") END AS name,
         -- "TOWN OF STETTIN - MARATHON COUNTY", or only "MARATHON COUNTY" in 2010.
         CASE WHEN office."State_Abbr" = 'WI' THEN regexp_replace(upper(office."Jurisdiction_Name"), '^.* - ', '') END AS wisconsin_county
  FROM survey_offices office
), placed AS (
  SELECT named.eavs_row_id, named."State_Abbr", named."FIPSCode", named.name, listed.place_id AS listed_id, listed.county_fips_2020 AS listed_2020,
         listed.county_fips_2022 AS listed_2022, listed.geo_resolution AS listed_as, county.county_fips_2022 AS wisconsin_fips,
         named.wisconsin_county, town.county_fips_2022 AS region
  FROM named
  LEFT JOIN survey_listed_places listed ON listed."State_Abbr" = named."State_Abbr" AND listed.name = named.name
    AND named."Year" BETWEEN listed.first_year AND listed.last_year
  LEFT JOIN counties county ON county."State_Abbr" = named."State_Abbr" AND named.wisconsin_county LIKE '% COUNTY'
    AND county.county_key = county_key(named.wisconsin_county)
  LEFT JOIN ct_towns town ON town.town_fips_2020 = named."FIPSCode"
)
SELECT eavs_row_id,
       CASE WHEN listed_id IS NOT NULL THEN listed_id
            WHEN "State_Abbr" = 'WI' AND wisconsin_county = name AND wisconsin_fips IS NOT NULL THEN wisconsin_fips
            WHEN "State_Abbr" = 'WI' AND "FIPSCode" IS NOT NULL THEN 'WI_' || "FIPSCode"
            WHEN "State_Abbr" = 'WI' THEN 'WI_NAME_' || trim(regexp_replace(name, '[^A-Z0-9]+', '_', 'g'), '_')
            WHEN "FIPSCode" LIKE '%00000' THEN left("FIPSCode", 5)
            ELSE "FIPSCode" END AS place_id,
       CASE WHEN listed_id IS NOT NULL THEN listed_2020 WHEN "State_Abbr" = 'WI' THEN wisconsin_fips ELSE left("FIPSCode", 5) END AS county_fips_2020,
       CASE WHEN listed_id IS NOT NULL THEN listed_2022 WHEN "State_Abbr" = 'WI' THEN wisconsin_fips ELSE coalesce(region, left("FIPSCode", 5)) END AS county_fips_2022,
       CASE WHEN listed_id IS NOT NULL THEN listed_as
            WHEN "State_Abbr" = 'WI' AND wisconsin_county = 'MULTIPLE COUNTIES' THEN 'multi_county'
            WHEN "State_Abbr" = 'WI' AND wisconsin_fips IS NULL THEN 'unmapped'
            WHEN "State_Abbr" = 'WI' AND wisconsin_county = name THEN 'county'
            WHEN "State_Abbr" <> 'WI' AND "FIPSCode" LIKE '%00000' THEN 'county'
            ELSE 'municipality_single_county' END AS geo_resolution
FROM placed
