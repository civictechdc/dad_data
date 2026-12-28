-- The survey's numbers that no correction marks as wrong. A few places have no code of their own, so their name stands in for it.
WITH patterns AS (
  SELECT DISTINCT names.question, correction.wrong_columns
  FROM (SELECT DISTINCT wrong_columns FROM survey_corrections WHERE level = 'row') correction
  JOIN (SELECT DISTINCT question FROM survey_numbers) names ON regexp_like(names.question, correction.wrong_columns)
),
wrong AS (
  SELECT DISTINCT correction.survey_row, patterns.question
  FROM survey_corrections correction JOIN patterns ON patterns.wrong_columns = correction.wrong_columns
  WHERE correction.level = 'row'
),
clean AS (
  SELECT numbers.eavs_row_id, numbers.question, numbers.number
  FROM wrong
  RIGHT JOIN survey_numbers numbers
    ON wrong.survey_row = regexp_replace(numbers.eavs_row_id, '[|][0-9]+$', '')
    AND wrong.question = numbers.question
  WHERE wrong.question IS NULL
)
SELECT clean.eavs_row_id, clean.question, split_part(clean.question, '_', 1) AS section,
  CAST(split_part(clean.eavs_row_id, '|', 1) AS BIGINT) AS "Year", split_part(clean.eavs_row_id, '|', 2) AS "State_Abbr",
  coalesce(nullif(split_part(clean.eavs_row_id, '|', 3), 'NA'), split_part(clean.eavs_row_id, '|', 4)) AS office_code,
  clean.number, usual.size, usual.usual_size
FROM survey_usual_numbers usual
RIGHT JOIN clean ON usual.eavs_row_id = clean.eavs_row_id AND usual.question = clean.question
