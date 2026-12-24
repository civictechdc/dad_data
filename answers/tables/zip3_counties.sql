-- How many of each county's people live under each first three digits of a ZIP code. The census file
-- has no counts for the smallest territories, where each ZIP code counts the same.
SELECT left(zip5, 3) AS zip3, county_fips_2022, "State_Abbr", sum(coalesce(people, 1)) AS people
FROM zip_counties
GROUP BY left(zip5, 3), county_fips_2022, "State_Abbr"
HAVING sum(coalesce(people, 1)) > 0
