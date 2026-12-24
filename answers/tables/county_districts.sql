-- How each county's adults divide among congressional districts, counted block by block in 2020.
SELECT congress, cd_geoid, "State_Abbr", county_fips_2022 AS county, 'block_vap_2020' AS weight_basis, share_of_adults AS share,
       adults AS weight, count(*) OVER (PARTITION BY congress, county_fips_2022) > 1 AS is_split,
       min(cd_geoid) OVER (PARTITION BY congress, "State_Abbr") = max(cd_geoid) OVER (PARTITION BY congress, "State_Abbr") AS is_whole_state
FROM county_district_people
WHERE adults > 0
