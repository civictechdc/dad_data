-- How many of each county's people live under each first three digits of a ZIP code.
SELECT left(zip5, 3) AS zip3, county_fips_2022, "State_Abbr", sum(people) AS people
FROM zip_county_people
GROUP BY left(zip5, 3), county_fips_2022, "State_Abbr"
