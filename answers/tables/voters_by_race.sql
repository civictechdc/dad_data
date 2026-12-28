-- The share of registered voters by race, in states that ask voters their race. The groups are the ones
-- on each state's own form, not the federal ones. Louisiana counts only white, Black and other voters.
WITH florida AS (
  -- Only the latest count of each year is used, and rows that add up other rows are left out.
  SELECT *, regexp_replace(code(race_group), '\s+', ' ', 'g') AS race,
         coalesce(sort_key(election_label), '') = max(coalesce(sort_key(election_label), '')) OVER (PARTITION BY "Year", county_fips_2022) AS is_latest
  FROM (SELECT *, election_kind(election) AS kind, min(election_kind(election)) OVER (PARTITION BY "Year") AS best FROM fl_voters_by_race) f
  WHERE kind = best
), totals AS (
  SELECT 'al_vr_race' AS source, "Year", county_fips_2022, registered_voters AS voters, voters_black AS black,
         voters_hispanic AS hispanic, voters_white AS white, voters_asian AS asian
  FROM al_voters_by_race
  UNION ALL SELECT 'la_vr_race', "Year", county_fips_2022, registered_voters, voters_black, NULL, voters_white, NULL FROM la_voters_by_race
  UNION ALL SELECT 'sc_vr_race', "Year", county_fips_2022, registered_voters, voters_black, voters_hispanic, voters_white, voters_asian FROM sc_voters_by_race
  UNION ALL
  SELECT 'fl_bookclosing', "Year", county_fips_2022, sum(voters),
         sum(CASE WHEN regexp_like(race, 'black|african') THEN voters ELSE 0.0 END),
         sum(CASE WHEN regexp_like(race, 'hisp|latin') THEN voters ELSE 0.0 END),
         sum(CASE WHEN regexp_like(race, 'white|cauc') THEN voters ELSE 0.0 END),
         sum(CASE WHEN regexp_like(race, 'asian|^api$') THEN voters ELSE 0.0 END)
  FROM florida
  WHERE is_latest AND voters >= 0
    AND NOT (coalesce(race, '') IN ('county total', 'statewide total', 'subtotal')
             OR regexp_like(coalesce(race, ''), '^(grand\s+)?total\b|^all\b'))
  GROUP BY "Year", county_fips_2022
  UNION ALL
  SELECT 'nc_voter_roll', "Year", county_fips_2022, sum(coalesce(voter_count, 0.0)),
         sum(CASE WHEN upper(race_code) = 'B' THEN coalesce(voter_count, 0.0) ELSE 0.0 END),
         NULL, -- The public file leaves out who is Hispanic.
         sum(CASE WHEN upper(race_code) = 'W' THEN coalesce(voter_count, 0.0) ELSE 0.0 END),
         sum(CASE WHEN upper(race_code) = 'A' THEN coalesce(voter_count, 0.0) ELSE 0.0 END)
  FROM nc_voters_by_race
  WHERE upper(status) IN ('A', 'I')
  GROUP BY "Year", county_fips_2022
)
SELECT "Year", county_fips_2022, source AS svra_source, share(black, voters) AS svra_black_share,
       share(hispanic, voters) AS svra_hispanic_share, share(white, voters) AS svra_white_share,
       share(asian, voters) AS svra_asian_share, 'state_voter_file_legacy' AS svra_race_taxonomy_vintage
FROM totals
WHERE voters > 0
