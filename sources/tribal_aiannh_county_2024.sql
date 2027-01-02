WITH regions AS (
  -- Connecticut's planning regions are newer than the land file. Its land tracts kept their last six
  -- digits, while Long Island Sound coastal water tracts (990000, 990100) span multiple legacy
  -- counties and planning regions, so keep only tracts that map 1-to-1 to a single planning region.
  SELECT right(tract_geoid, 6) AS tract, min(left(tract_geoid, 5)) AS county
  FROM cvap_2020_2024_tract
  WHERE left(tract_geoid, 2) = '09'
  GROUP BY right(tract_geoid, 6)
  HAVING count(DISTINCT left(tract_geoid, 5)) = 1
),
tract_overlaps AS (
  -- The Census also draws statistical areas for tribes without a reservation (SDTSA and TDSA). They show
  -- where members live, and can cover whole counties. They are not tribal land.
  SELECT
    coalesce(regions.county, left(areas.tract_geoid, 5)) || right(areas.tract_geoid, 6) AS tract_geoid,
    areas.tract_land_sqm,
    areas.aiannh_name,
    CASE WHEN regexp_like(areas.aiannh_name, '(SDTSA|TDSA)$') THEN 'none' ELSE areas.aiannh_code END AS aiannh_code,
    CASE WHEN regexp_like(areas.aiannh_name, '(SDTSA|TDSA)$') THEN 0 ELSE areas.overlap_land_sqm END AS overlap_land_sqm
  FROM aiannh_tract_2020 areas
  LEFT JOIN regions ON left(areas.tract_geoid, 2) = '09' AND regions.tract = right(areas.tract_geoid, 6)
),
tracts AS (
  -- Areas can share land, so a tract's tribal land is never more than its land.
  SELECT
    tract_geoid,
    max(tract_land_sqm) AS land,
    least(coalesce(sum(overlap_land_sqm), 0), max(tract_land_sqm)) AS tribal_land,
    bool_or(aiannh_code <> 'none') AS has_overlap
  FROM tract_overlaps
  GROUP BY tract_geoid
),
land AS (
  SELECT
    left(tract_geoid, 5) AS county,
    sum(land) AS land,
    sum(tribal_land) AS tribal_land,
    count(*) AS tracts,
    count(CASE WHEN has_overlap THEN 1 END) AS overlap_tracts
  FROM tracts
  GROUP BY 1
),
areas AS (
  SELECT
    left(tract_geoid, 5) AS county,
    count(DISTINCT aiannh_code) AS areas,
    array_to_string(array_sort(array_agg(DISTINCT aiannh_code)), '|') AS codes,
    array_to_string(array_sort(array_agg(DISTINCT aiannh_name)), '|') AS names
  FROM tract_overlaps
  WHERE aiannh_code <> 'none'
  GROUP BY 1
),
voters AS (
  -- 1 is everyone, 3 is Native alone, 8 and 11 are Native with White or Black.
  SELECT
    county_fips_2022 AS county,
    max(geoname) AS geoname,
    sum(CASE WHEN lnnumber = 1 THEN cvap_est END) AS everyone,
    sum(CASE WHEN lnnumber = 3 THEN cvap_est END) AS native,
    sum(CASE WHEN lnnumber IN (3, 8, 11) THEN cvap_est END) AS native_or_mixed
  FROM cvap_2020_2024_county
  GROUP BY 1
),
on_tribal_land AS (
  SELECT
    left(voting.tract_geoid, 5) AS county,
    sum(voting.cvap_est * coalesce(share(tracts.tribal_land, tracts.land), 0)) AS voters
  FROM cvap_2020_2024_tract voting
  LEFT JOIN tracts ON tracts.tract_geoid = voting.tract_geoid
  GROUP BY 1
)
SELECT
  counties.county_fips_2022,
  counties.state_fips,
  counties."State_Abbr",
  voters.geoname,
  land.county IS NOT NULL AS has_rel2020_coverage,
  CASE WHEN land.county IS NOT NULL THEN areas.county IS NOT NULL END AS has_aiannh_overlap,
  CASE WHEN land.county IS NOT NULL THEN coalesce(areas.areas, 0) END AS aiannh_count,
  areas.codes AS aiannh_codes,
  areas.names AS aiannh_names,
  land.land AS county_land_area_sqm,
  land.tribal_land AS aiannh_land_area_sqm,
  share(land.tribal_land, land.land) AS aiannh_land_area_share,
  land.tracts AS total_tracts_2020,
  land.overlap_tracts AS aiannh_overlap_tracts_2020,
  voters.everyone AS total_cvap_est,
  voters.native AS aian_cvap_est,
  voters.native_or_mixed AS aian_alone_or_combo_cvap_est,
  share(voters.native, voters.everyone) AS aian_cvap_share,
  CASE WHEN land.county IS NOT NULL THEN on_tribal_land.voters END AS aiannh_tract_cvap_est,
  -- Tract counts are rounded, so they can add up to slightly more than the county.
  CASE
    WHEN land.county IS NULL THEN NULL
    WHEN on_tribal_land.voters > voters.everyone THEN 1
    ELSE share(on_tribal_land.voters, voters.everyone)
  END AS aiannh_tract_cvap_share,
  'spd15_1997' AS race_schema_vintage
FROM counties
LEFT JOIN land ON land.county = counties.county_fips_2022
LEFT JOIN areas ON areas.county = counties.county_fips_2022
LEFT JOIN voters ON voters.county = counties.county_fips_2022
LEFT JOIN on_tribal_land ON on_tribal_land.county = counties.county_fips_2022
