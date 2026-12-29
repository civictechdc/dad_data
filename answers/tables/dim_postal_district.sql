-- The Postal Service's districts, under both ways that its reports write each name. The weekly scores
-- use capitals ("DE-PA2") and the quarterly reports don't ("De-Pa2"), so neither finds the other.
SELECT district_name AS postal_district, initcap(district_name) AS report_name,
       count(DISTINCT zcta3) AS zcta3_count
FROM usps_spm_zcta3
WHERE district_name IS NOT NULL
GROUP BY district_name
