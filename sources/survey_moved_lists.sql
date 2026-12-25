-- Each list of numbers that we moved to another row, and how much better they fit there. An office gains when
-- our number is closer to what it usually has than the filed one is.
WITH moved AS (
  SELECT changed.question, split_part(changed.eavs_row_id, '|', 2) AS state_code, split_part(changed.eavs_row_id, '|', 1) AS filed_year,
    numbers.size - ln(changed.number + 0.5) + ln(changed.filed_number + 0.5) AS filed_size, numbers.size, numbers.usual_size
  FROM survey_changed_values changed
  JOIN survey_usual_numbers numbers ON numbers.eavs_row_id = changed.eavs_row_id AND numbers.question = changed.question
  WHERE changed.reason = 'other_row' AND changed.filed_number >= 0 AND changed.number >= 0 AND numbers.usual_size IS NOT NULL
),
gains AS (
  SELECT question, state_code, filed_year, least(abs(filed_size - usual_size), 3) - least(abs(size - usual_size), 3) AS gain
  FROM moved
)
SELECT question, state_code AS "State_Abbr", CAST(filed_year AS BIGINT) AS "Year", count(*) AS offices, sum(gain) AS gain,
  CAST(count(CASE WHEN gain < 0 THEN 1 END) AS DOUBLE) / count(*) AS share_fitting_worse,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('moved_numbers_fit.', gains.question) AND answer."State_Abbr" = gains.state_code
      AND answer.years = gains.filed_year
  ) AS answered
FROM gains GROUP BY question, state_code, filed_year
