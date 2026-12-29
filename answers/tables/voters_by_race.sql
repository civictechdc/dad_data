-- The share of registered voters by race, in states that ask voters their race. The groups are the ones
-- on each state's own form, not the federal ones. Louisiana counts only white, Black and other voters.
-- Everyone is in one group. A group of 1 to 10 voters gets no share, and the other shares never give its size away.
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
  -- One missing or impossible count leaves the whole unknown, and so every share. A group without a row has no count, not 0.
  -- Florida's own labels are "White, Not Hispanic" and "Black, Not Hispanic".
  UNION ALL
  SELECT 'fl_bookclosing', "Year", county_fips_2022, CASE WHEN min(coalesce(voters, -1.0)) >= 0 THEN sum(voters) END,
         sum(voters) FILTER (WHERE regexp_like(race, 'black|african')),
         sum(voters) FILTER (WHERE regexp_like(race, 'hisp|latin') AND NOT regexp_like(race, '\bno[nt]\b')),
         sum(voters) FILTER (WHERE regexp_like(race, 'white|cauc')), sum(voters) FILTER (WHERE regexp_like(race, '\basian|^api$'))
  FROM florida
  WHERE is_latest
    AND NOT (coalesce(race, '') IN ('county total', 'statewide total', 'subtotal')
             OR regexp_like(coalesce(race, ''), '^(grand\s+)?total\b|^all\b'))
  GROUP BY "Year", county_fips_2022
  UNION ALL
  SELECT 'nc_voter_roll', "Year", county_fips_2022, CASE WHEN min(coalesce(voter_count, -1.0)) >= 0 THEN sum(voter_count) END,
         sum(voter_count) FILTER (WHERE upper(race_code) = 'B'),
         NULL, -- The public file leaves out who is Hispanic.
         sum(voter_count) FILTER (WHERE upper(race_code) = 'W'), sum(voter_count) FILTER (WHERE upper(race_code) = 'A')
  FROM nc_voters_by_race
  WHERE upper(status) IN ('A', 'I')
  GROUP BY "Year", county_fips_2022
), by_group AS (
  SELECT source, "Year", county_fips_2022, voters, unnest(make_array('black', 'hispanic', 'white', 'asian')) AS race,
         unnest(make_array(black, hispanic, white, asian)) AS n
  FROM totals
), counted AS (
  -- Anyone can take the groups that have a share from the whole. That leaves the small groups, and voters of every other race.
  SELECT *, voters - coalesce(sum(n) FILTER (WHERE enough_voters(n)) OVER county, 0.0) AS left_over,
         coalesce(sum(n) FILTER (WHERE n > 0) OVER county, 0.0) <= voters AS fits,
         count(n) FILTER (WHERE NOT enough_voters(n)) OVER county AS small_groups,
         min(n) FILTER (WHERE n > 0 AND enough_voters(n)) OVER county AS smallest
  FROM by_group
  WINDOW county AS (PARTITION BY source, "Year", county_fips_2022)
), screened AS (
  -- Groups that add up to more than the whole, small ones too, have a wrong number among them, so none has a share.
  -- Where too few are left over, the smallest group with a share loses it too, and joins them.
  SELECT *, fits AND enough_voters(voters) AND voters > 0 AND enough_voters(n)
            AND (n = 0 OR enough_left_over(left_over, small_groups) OR n > smallest) AS is_shown
  FROM counted
)
SELECT "Year", county_fips_2022, source AS svra_source,
       max(share(n, voters)) FILTER (WHERE is_shown AND race = 'black') AS svra_black_share,
       max(share(n, voters)) FILTER (WHERE is_shown AND race = 'hispanic') AS svra_hispanic_share,
       max(share(n, voters)) FILTER (WHERE is_shown AND race = 'white') AS svra_white_share,
       max(share(n, voters)) FILTER (WHERE is_shown AND race = 'asian') AS svra_asian_share,
       'state_voter_file_legacy' AS svra_race_taxonomy_vintage
FROM screened
GROUP BY "Year", county_fips_2022, source
