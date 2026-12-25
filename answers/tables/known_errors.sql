-- What each known error in the survey marks, in each of its years: a town, a county, or, without a
-- `fips_10_digit`, a whole state. Answers that the file lost are in `lost_answer_errors`.
WITH errors AS (
  SELECT state_abbr, scope, places, marks,
         CAST(unnest(string_to_array(years, ';')) AS BIGINT) AS "Year"
  FROM upstream_errata
  WHERE NOT array_has(string_to_array(marks, ';'), 'answers_lost')
), placed AS (
  SELECT "Year", state_abbr, marks, NULL AS fips_10_digit FROM errors WHERE code(scope) = 'statewide' OR places IS NULL
  UNION ALL
  SELECT "Year", state_abbr, marks, unnest(string_to_array(places, ';')) FROM errors WHERE places IS NOT NULL
)
SELECT p."Year", p.state_abbr AS "State_Abbr", p.fips_10_digit, string_to_array(p.marks, ';') AS marks,
       coalesce(t.planning_region_fips, left(p.fips_10_digit, 5)) AS county_fips_2022
FROM placed p
LEFT JOIN ct_towns t ON t.legacy_cousub_fips = p.fips_10_digit
