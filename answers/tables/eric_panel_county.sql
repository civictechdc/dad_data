-- Registered and removed voters from the study of states that left ERIC. The registered count is
-- a snapshot: November if there is one, then October, December and the latest other month.
WITH ranked AS (
  SELECT *, CASE month WHEN 11 THEN 0 WHEN 10 THEN 1 WHEN 12 THEN 2 ELSE 100 - month END AS choice
  FROM eric_exit_registration
  WHERE county_fips_2022 IS NOT NULL
)
SELECT "Year", county_fips_2022,
       first_value(active_voters ORDER BY choice) FILTER (WHERE active_voters IS NOT NULL) AS eric_panel_active_registered,
       sum(removed_voters) AS eric_panel_removed_total,
       first_value(eric_status ORDER BY choice) AS county_status
FROM ranked
GROUP BY "Year", county_fips_2022
