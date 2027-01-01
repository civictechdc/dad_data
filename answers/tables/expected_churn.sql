-- Voters expected to leave a county's rolls in one year because they moved or died, on 2022 county codes.
-- The share of tax returns that moved away stands for the share of voting-age citizens who did. Every
-- year uses the newest count of those citizens.
WITH counties AS (
  SELECT d."Year", coalesce(b.county_fips_2022, d.county_fips) AS county_fips_2022,
         sum(d.deaths * coalesce(b.voter_share_of_2020_county, 1.0)) AS died,
         sum(m.returns_that_left * coalesce(b.voter_share_of_2020_county, 1.0))
           / sum((m.returns_that_left + m.returns_that_stayed) * coalesce(b.voter_share_of_2020_county, 1.0)) AS share_who_left
  FROM county_deaths d
  LEFT JOIN county_moves m ON m."Year" = d."Year" AND m.county_fips = d.county_fips
  LEFT JOIN bridge_county_2020_2022 b ON b.county_fips_2020 = d.county_fips
  -- Older years and odd years only serve to check the voters taken off the list because they died.
  WHERE d."Year" >= 2018 AND d."Year" % 2 = 0
  GROUP BY d."Year", coalesce(b.county_fips_2022, d.county_fips)
), counted AS (
  SELECT c."Year", c.county_fips_2022, c.share_who_left * v.cvap_5yr_est AS moved, c.died, v.cvap_5yr_est AS voters
  FROM counties c
  JOIN county_cvap v ON v.county_fips_2022 = c.county_fips_2022
)
SELECT "Year", county_fips_2022, moved AS expected_migration_outflow_count, died AS expected_adult_deaths_count,
       moved + died AS expected_natural_churn_count, share(moved + died, voters) AS expected_natural_churn_rate,
       moved + died IS NOT NULL AS churn_components_complete
FROM counted
