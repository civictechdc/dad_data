-- Two answers that only the 2024 survey asked for in two parts, added up again so that a state can be compared across
-- years. That year, registrations through an automatic program left the motor vehicle offices' number, and notices
-- that voters answered with a new address left the number of those who confirmed. The 2026 survey moves both back
-- (questions A4e and A11b), and its count of automatic registrations (A10a) is a part of them, not an addition.
WITH marked AS (
  -- An office with an inconsistent number in a series is left out of it.
  SELECT DISTINCT eavs_row_id, CASE WHEN question LIKE 'reg%' THEN 'motor_vehicle_registrations' ELSE 'answered_notices' END AS series
  FROM survey_inconsistent_numbers
  WHERE level = 'office'
    AND question IN ('reg_tot', 'regtot_dmv', 'regtot_automatic', 'confnotc_tot', 'confnotc_nochange', 'confnotc_update')
), answers AS (
  SELECT j.eavs_row_id, j."Year", j."State_Abbr", j.voters, j."Year" = 2024 AS is_split, unnest(make_array(
           named_struct('series', 'motor_vehicle_registrations', 'total', j.reg_tot, 'part', d.regtot_dmv, 'apart', d.regtot_automatic,
                        'part_applies', c.regtot_dmv IS DISTINCT FROM -88, 'apart_applies', c.regtot_automatic IS DISTINCT FROM -88),
           named_struct('series', 'answered_notices', 'total', j.confnotc_tot, 'part', j.confnotc_nochange, 'apart', j.confnotc_update,
                        'part_applies', c.confnotc_nochange IS DISTINCT FROM -88, 'apart_applies', c.confnotc_update IS DISTINCT FROM -88))) AS answer
  FROM jurisdictions j
  JOIN timeseries_details d ON d.eavs_row_id = j.eavs_row_id
  LEFT JOIN timeseries_codes c ON c.eavs_row_id = j.eavs_row_id
), numbers AS (
  SELECT a."Year", a."State_Abbr", a.answer['series'] AS series, a.voters, a.answer['total'] AS total, m.eavs_row_id IS NULL AS is_sound,
         CASE WHEN is_split THEN a.answer['apart'] END AS apart,
         -- An office that can't tell the two apart gives one number and says that the other isn't available.
         is_split AND (a.answer['part'] IS NULL AND a.answer['part_applies'] OR a.answer['apart'] IS NULL AND a.answer['apart_applies']) AS is_one_number,
         CASE WHEN NOT is_split THEN a.answer['part']
              WHEN coalesce(a.answer['part'], a.answer['apart']) IS NOT NULL THEN coalesce(a.answer['part'], 0) + coalesce(a.answer['apart'], 0)
         END AS combined
  FROM answers a
  LEFT JOIN marked m ON m.eavs_row_id = a.eavs_row_id AND m.series = a.answer['series']
), offices AS (
  SELECT *, is_sound AND total > 0 AND coalesce(combined BETWEEN 0 AND total, false) AS is_counted FROM numbers
), states AS (
  SELECT "Year", "State_Abbr", series, count(*) AS offices, count(*) FILTER (WHERE is_counted) AS offices_counted,
         count(*) FILTER (WHERE is_counted AND is_one_number) AS offices_with_one_number,
         coalesce(sum(voters), 0) AS voters, coalesce(sum(voters) FILTER (WHERE is_counted), 0) AS voters_counted,
         sum(total) FILTER (WHERE is_counted) AS total_counted, sum(combined) FILTER (WHERE is_counted) AS combined,
         sum(apart) FILTER (WHERE is_counted) AS asked_apart
  FROM offices
  GROUP BY "Year", "State_Abbr", series
)
SELECT states.*, proportion(combined, total_counted) AS combined_share, proportion(voters_counted, voters) AS coverage_share
FROM states
-- Nobody answered in a year that didn't ask.
JOIN (SELECT "Year", series FROM states GROUP BY "Year", series HAVING sum(offices_counted) > 0) asked
  ON asked."Year" = states."Year" AND asked.series = states.series
