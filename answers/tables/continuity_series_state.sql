-- Two answers that only the 2024 survey asked for in two parts, added up again so that a state can be compared across
-- years. That year, registrations through an automatic program left the motor vehicle offices' number, and notices
-- that voters answered with a new address left the number of those who confirmed. The 2026 survey moves both back
-- (questions A4e and A11b), and its count of automatic registrations (A10a) is a part of them, not an addition.
-- Alaska's program never was a part of them. It signs up people who apply for the state's yearly dividend, and until
-- 2022 the state listed those under "other" (760,797 that year), so its automatic ones aren't added here.
--
-- An office counts only where its sum is known: it gave both parts, or says that one of them doesn't apply to it. An
-- office that can't tell them apart gives one number and says that the other isn't available. That number stands for
-- both if everything the office listed, such as all the ways to register, adds up to exactly its total without the
-- other part, and at most a tenth of it is under "other". The missing part could be there: Wisconsin put 81% of its
-- notices of 2024 there, as "unknown if returned". One form more or less, or an inconsistent number on that list, and
-- it proves nothing. Any other gap leaves the office out. It is never a zero.
WITH inconsistent AS (
  SELECT eavs_row_id, question FROM survey_inconsistent_numbers WHERE level = 'office'
), marked AS (
  -- An office with an inconsistent number in a series is left out of it.
  SELECT DISTINCT eavs_row_id, CASE WHEN question LIKE 'reg%' THEN 'motor_vehicle_registrations' ELSE 'answered_notices' END AS series
  FROM inconsistent
  WHERE question IN ('reg_tot', 'regtot_dmv', 'regtot_automatic', 'confnotc_tot', 'confnotc_nochange', 'confnotc_update')
), given AS (
  SELECT t.eavs_row_id, unnest(make_array({each number in timeseries: '$c'}, {each number in timeseries_details: '$c'})) AS question,
         unnest(make_array({each number in timeseries: t.$c}, {each number in timeseries_details: d.$c})) AS number
  FROM timeseries t
  JOIN timeseries_details d ON d.eavs_row_id = t.eavs_row_id
  WHERE t."Year" = 2024
), listed AS (
  -- What an office's list adds up to: the ways to register, or what became of the notices. It is the list with the part.
  SELECT g.eavs_row_id, part.question AS part, CASE WHEN count(i.question) = 0 THEN sum(g.number) END AS added,
         coalesce(sum(g.number) FILTER (WHERE regexp_like(g.question, '_oth[0-9]*$')), 0) AS other
  FROM survey_lists part
  JOIN survey_lists other ON other.total = part.total AND other.list = part.list
  JOIN given g ON g.question = other.question
  LEFT JOIN inconsistent i ON i.eavs_row_id = g.eavs_row_id AND i.question = g.question
  WHERE part.question IN ('regtot_dmv', 'confnotc_nochange')
  GROUP BY g.eavs_row_id, part.question
), answers AS (
  SELECT j.eavs_row_id, j."Year", j."State_Abbr", j.voters, j."Year" = 2024 AS is_split, unnest(make_array(
           named_struct('series', 'motor_vehicle_registrations', 'total', j.reg_tot, 'part', d.regtot_dmv,
                        'apart', CASE WHEN j."State_Abbr" <> 'AK' THEN d.regtot_automatic END, 'part_code', c.regtot_dmv,
                        'apart_code', CASE WHEN j."State_Abbr" = 'AK' THEN -88 ELSE c.regtot_automatic END, 'question', 'regtot_dmv'),
           named_struct('series', 'answered_notices', 'total', j.confnotc_tot, 'part', j.confnotc_nochange, 'apart', j.confnotc_update,
                        'part_code', c.confnotc_nochange, 'apart_code', c.confnotc_update, 'question', 'confnotc_nochange'))) AS answer
  FROM jurisdictions j
  JOIN timeseries_details d ON d.eavs_row_id = j.eavs_row_id
  LEFT JOIN timeseries_codes c ON c.eavs_row_id = j.eavs_row_id
), numbers AS (
  SELECT a."Year", a."State_Abbr", a.is_split, a.voters, a.answer['series'] AS series, a.answer['total'] AS total, a.answer['part'] AS part,
         CASE WHEN is_split THEN a.answer['apart'] END AS apart, m.eavs_row_id IS NULL AS is_sound,
         is_split AND (a.answer['part'] IS NOT NULL OR a.answer['part_code'] IS NOT DISTINCT FROM -88)
                  AND (a.answer['apart'] IS NOT NULL OR a.answer['apart_code'] IS NOT DISTINCT FROM -88) AS has_both,
         is_split AND (a.answer['part_code'] IS NOT DISTINCT FROM -99 OR a.answer['apart_code'] IS NOT DISTINCT FROM -99)
                  AND coalesce(l.added = a.answer['total'] AND l.other <= 0.1 * l.added, false) AS is_one_number
  FROM answers a
  LEFT JOIN marked m ON m.eavs_row_id = a.eavs_row_id AND m.series = a.answer['series']
  LEFT JOIN listed l ON l.eavs_row_id = a.eavs_row_id AND l.part = a.answer['question']
), added AS (
  SELECT *, CASE WHEN NOT is_split THEN part
                 WHEN (has_both OR is_one_number) AND coalesce(part, apart) IS NOT NULL THEN coalesce(part, 0) + coalesce(apart, 0) END AS combined
  FROM numbers
), offices AS (
  SELECT *, is_sound AND total > 0 AND coalesce(combined BETWEEN 0 AND total, false) AS is_counted FROM added
), states AS (
  SELECT "Year", "State_Abbr", series, count(*) AS offices, count(*) FILTER (WHERE is_counted) AS offices_counted,
         count(*) FILTER (WHERE is_counted AND is_one_number AND NOT has_both) AS offices_with_one_number,
         coalesce(sum(voters), 0) AS voters, coalesce(sum(voters) FILTER (WHERE is_counted), 0) AS voters_counted,
         sum(total) FILTER (WHERE is_counted) AS total_counted, sum(combined) FILTER (WHERE is_counted) AS combined,
         sum(voters) FILTER (WHERE is_counted AND has_both) AS voters_split, sum(total) FILTER (WHERE is_counted AND has_both) AS total_split,
         sum(combined) FILTER (WHERE is_counted AND has_both) AS combined_split, sum(apart) FILTER (WHERE is_counted AND has_both) AS asked_apart
  FROM offices
  GROUP BY "Year", "State_Abbr", series
)
SELECT states.*, proportion(combined, total_counted) AS combined_share, proportion(voters_counted, voters) AS coverage_share
FROM states
-- Nobody answered in a year that didn't ask.
JOIN (SELECT "Year", series FROM states GROUP BY "Year", series HAVING sum(offices_counted) > 0) asked
  ON asked."Year" = states."Year" AND asked.series = states.series
