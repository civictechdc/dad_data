-- Adds up the blocks in each town first, which leaves few rows to join.
WITH parts AS (
  SELECT d.congress, d.cd_geoid, b.town_fips_2020, sum(b.people) AS people, sum(b.adults) AS adults
  FROM census_blocks_2020 b
  JOIN census_block_districts d ON d.block_geoid_2020 = b.block_geoid_2020
  WHERE b.people > 0 AND left(d.cd_geoid, 2) <> '72'
  GROUP BY d.congress, d.cd_geoid, b.town_fips_2020
), counties AS (
  SELECT p.congress, p.cd_geoid, coalesce(t.county_fips_2022, left(p.town_fips_2020, 5)) AS county_fips_2022,
         sum(p.people) AS people, sum(p.adults) AS adults
  FROM parts p
  LEFT JOIN ct_towns t ON t.town_fips_2020 = p.town_fips_2020
  GROUP BY p.congress, p.cd_geoid, coalesce(t.county_fips_2022, left(p.town_fips_2020, 5))
)
SELECT c.congress, c.cd_geoid, c.county_fips_2022, s."State_Abbr", c.people, c.adults,
       CAST(c.adults AS DOUBLE) / sum(c.adults) OVER (PARTITION BY c.congress, c.county_fips_2022) AS share_of_adults
FROM counties c
JOIN states s ON s.state_fips = left(c.county_fips_2022, 2)
