-- Adds up the blocks in each town first, which leaves few rows to join.
WITH parts AS (
  SELECT z.zip5, b.town_fips_2020, sum(b.people) AS people
  FROM census_blocks_2020 b
  JOIN census_block_zips z ON z.block_geoid_2020 = b.block_geoid_2020
  WHERE b.people > 0
  GROUP BY z.zip5, b.town_fips_2020
), counties AS (
  SELECT p.zip5, coalesce(t.county_fips_2022, left(p.town_fips_2020, 5)) AS county_fips_2022, sum(p.people) AS people
  FROM parts p
  LEFT JOIN ct_towns t ON t.town_fips_2020 = p.town_fips_2020
  GROUP BY p.zip5, coalesce(t.county_fips_2022, left(p.town_fips_2020, 5))
)
SELECT c.zip5, c.county_fips_2022, s."State_Abbr", c.people,
       CAST(c.people AS DOUBLE) / sum(c.people) OVER (PARTITION BY c.zip5) AS share_of_zip
FROM counties c
JOIN states s ON s.state_fips = left(c.county_fips_2022, 2)
