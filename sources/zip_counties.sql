-- Adds up the blocks in each town first, which leaves few rows to join.
WITH parts AS (
  SELECT z.zip5, coalesce(b.town_fips_2020, left(z.block_geoid_2020, 5)) AS place, sum(b.people) AS people, count(*) AS blocks
  FROM census_block_zips z
  LEFT JOIN census_blocks_2020 b ON b.block_geoid_2020 = z.block_geoid_2020
  GROUP BY z.zip5, coalesce(b.town_fips_2020, left(z.block_geoid_2020, 5))
), counties AS (
  SELECT p.zip5, coalesce(t.county_fips_2022, left(p.place, 5)) AS county_fips_2022, sum(p.people) AS people, sum(p.blocks) AS blocks
  FROM parts p
  LEFT JOIN ct_towns t ON t.town_fips_2020 = p.place
  GROUP BY p.zip5, coalesce(t.county_fips_2022, left(p.place, 5))
), areas AS (
  -- Where nobody was counted, each block counts the same.
  SELECT *, CASE WHEN sum(people) OVER (PARTITION BY zip5) > 0 THEN CAST(people AS DOUBLE) / sum(people) OVER (PARTITION BY zip5)
                 ELSE CAST(blocks AS DOUBLE) / sum(blocks) OVER (PARTITION BY zip5) END AS share
  FROM counties
), offices AS (
  SELECT o.zip5, o.office_zip5, row_number() OVER (PARTITION BY o.zip5 ORDER BY o.offices DESC, o.office_zip5) AS place
  FROM usps_zip_offices_2026 o
  LEFT ANTI JOIN areas a ON a.zip5 = o.zip5
  LEFT ANTI JOIN zip_county_corrections c ON c.zip5 = o.zip5
  WHERE o.office_zip5 IN (SELECT zip5 FROM areas)
), every_zip AS (
  SELECT zip5, county_fips_2022, people, share, true AS has_area FROM areas
  UNION ALL
  SELECT o.zip5, a.county_fips_2022, 0, a.share, false
  FROM offices o
  JOIN areas a ON a.zip5 = o.office_zip5
  WHERE o.place = 1
  UNION ALL
  -- Boxes for a place in one county at a post office in another.
  SELECT zip5, county_fips_2022, 0, 1.0, false FROM zip_county_corrections
)
SELECT z.zip5, z.county_fips_2022, s."State_Abbr", z.people, z.share AS share_of_zip, z.has_area,
       row_number() OVER (PARTITION BY z.zip5 ORDER BY z.share DESC, z.county_fips_2022) = 1 AS is_main_county
FROM every_zip z
JOIN states s ON s.state_fips = left(z.county_fips_2022, 2)
WHERE z.share > 0
