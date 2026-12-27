-- Offices that answered a section of the survey with the numbers they gave in an earlier year. A few equal numbers can be chance,
-- the more so the smaller they are. So each different one counts by its size, and what the offices of a state repeat from the same
-- year is added up. Honest answers reach 11.5 at most.
WITH worker_ratio_spread AS (
  SELECT w."State_Abbr", w."Year",
    count(*) AS n_all,
    percentile_cont(0.03) WITHIN GROUP (ORDER BY w.number / p.number) AS p03,
    percentile_cont(0.97) WITHIN GROUP (ORDER BY w.number / p.number) AS p97
  FROM survey_unmarked_numbers w
  JOIN survey_unmarked_numbers p ON p.eavs_row_id = w.eavs_row_id AND p.question = 'precinct_tot'
  WHERE w.question = 'pworker_tot' AND w.number > 0 AND p.number > 0
  GROUP BY w."State_Abbr", w."Year"
),
worker_ratio_counts AS (
  SELECT w."State_Abbr", w."Year", w.number / p.number AS each_precinct, count(*) AS offices
  FROM survey_unmarked_numbers w
  JOIN survey_unmarked_numbers p ON p.eavs_row_id = w.eavs_row_id AND p.question = 'precinct_tot'
  WHERE w.question = 'pworker_tot' AND w.number > 0 AND p.number >= 3
  GROUP BY w."State_Abbr", w."Year", w.number / p.number
),
worker_minimums AS (
  SELECT "State_Abbr", "Year" FROM worker_ratio_spread WHERE n_all >= 10 AND p03 = p97
  UNION
  SELECT "State_Abbr", "Year" FROM worker_ratio_counts
  GROUP BY "State_Abbr", "Year"
  HAVING sum(offices) >= 15 AND 10 * max(offices) >= 9 * sum(offices)
),
numbers AS (
  SELECT eavs_row_id, "State_Abbr", "Year", office_code, question, number,
    CASE WHEN regexp_like(question, '^(trans|retrn|count|rej|fwab|fpca|uocv)_') THEN 'overseas'
      WHEN regexp_like(question, '^reg(new|dup|rej|tot)?_') THEN 'reg'
      WHEN regexp_like(question, '^pworker_(under18|18to25|26to40|41to60|61to70|over70)$') THEN 'pworker_age'
      ELSE split_part(question, '_', 1) END AS section
  FROM survey_unmarked_numbers
  WHERE number >= 1
    -- Polling places, precincts, poll-worker totals/day counts, drop boxes and machines often stay as they are.
    -- Six-bin poll-worker age distributions change as workers age and turn over, so they stay checked under pworker_age.
    AND NOT regexp_like(question, '^(pollplace|precinct|pworker_(tot|ed|ev)$|dropbox)|_count[12]$')
    AND NOT (regexp_like(question, '^pworker_(under18|18to25|26to40|41to60|61to70|over70)$')
      AND (EXISTS (SELECT 1 FROM worker_minimums wm WHERE wm."State_Abbr" = survey_unmarked_numbers."State_Abbr" AND wm."Year" = survey_unmarked_numbers."Year")
        OR EXISTS (SELECT 1 FROM survey_fixed_shares fs WHERE fs.is_fixed AND fs."State_Abbr" = survey_unmarked_numbers."State_Abbr" AND fs."Year" = survey_unmarked_numbers."Year" AND (fs.question = survey_unmarked_numbers.question OR fs.other_question = survey_unmarked_numbers.question))))
),
same AS (
  SELECT DISTINCT one.eavs_row_id, other.eavs_row_id AS other_row_id, one.section, one.number
  FROM numbers one JOIN numbers other ON other.question = one.question AND other.office_code = one.office_code
    AND other."State_Abbr" = one."State_Abbr" AND other.number = one.number AND other."Year" < one."Year"
),
-- The largest number is often the sum of the others, so it proves nothing more.
candidates AS (
  SELECT eavs_row_id, other_row_id, section, count(*) AS different_numbers, sum(ln(1 + number / 3)) - max(ln(1 + number / 3)) AS weight
  FROM same GROUP BY eavs_row_id, other_row_id, section HAVING count(*) >= 3
),
compared AS (
  SELECT candidates.eavs_row_id, candidates.other_row_id, candidates.section, candidates.different_numbers, candidates.weight,
    count(*) AS questions, count(CASE WHEN one.number = other.number THEN 1 END) AS same_numbers
  FROM candidates JOIN numbers one ON one.eavs_row_id = candidates.eavs_row_id AND one.section = candidates.section
    JOIN numbers other ON other.eavs_row_id = candidates.other_row_id AND other.question = one.question
  -- One or two ballots more or less say little about where the others come from.
  WHERE greatest(one.number, other.number) >= 3
  GROUP BY candidates.eavs_row_id, candidates.other_row_id, candidates.section, candidates.different_numbers, candidates.weight
),
repeated AS (
  SELECT *, split_part(eavs_row_id, '|', 2) AS state_code, split_part(eavs_row_id, '|', 1) AS filed_year, split_part(other_row_id, '|', 1) AS other_year
  FROM compared WHERE same_numbers >= 0.8 * questions AND weight >= 2
)
SELECT eavs_row_id, other_row_id, section, state_code AS "State_Abbr", CAST(filed_year AS BIGINT) AS "Year", split_part(eavs_row_id, '|', 4) AS office_name,
  questions, same_numbers, different_numbers, weight,
  sum(weight) OVER (PARTITION BY state_code, filed_year, other_year, section) AS state_weight,
  sum(weight) OVER (PARTITION BY state_code, filed_year, other_year, section) >= 12 AS filed_again,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('own_year.', repeated.section) AND answer."State_Abbr" = repeated.state_code AND answer.years = repeated.filed_year
  ) AS answered
FROM repeated
