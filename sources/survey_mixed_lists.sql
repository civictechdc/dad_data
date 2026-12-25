-- Questions whose numbers fit the office on the same line of a list sorted another way. The 2012 voting
-- machines were like that: a list by name, pasted next to a list by code.
WITH offices AS (
  SELECT eavs_row_id, split_part(eavs_row_id, '|', 1) AS filed_year, split_part(eavs_row_id, '|', 2) AS state_code,
    split_part(eavs_row_id, '|', 3) AS office_code, split_part(eavs_row_id, '|', 4) AS office_name
  FROM survey_place_codes WHERE split_part(eavs_row_id, '|', 5) = '1' AND split_part(eavs_row_id, '|', 3) <> 'NA'
),
lines AS (
  SELECT eavs_row_id, filed_year, state_code,
    row_number() OVER (PARTITION BY filed_year, state_code ORDER BY office_code, office_name) AS line_by_code,
    row_number() OVER (PARTITION BY filed_year, state_code ORDER BY office_name, office_code) AS line_by_name
  FROM offices
),
other_rows AS (
  SELECT 'name' AS numbers_sorted_by, by_name.eavs_row_id, by_code.eavs_row_id AS other_row_id
  FROM lines by_name JOIN lines by_code ON by_code.filed_year = by_name.filed_year AND by_code.state_code = by_name.state_code
    AND by_code.line_by_code = by_name.line_by_name
  WHERE by_code.eavs_row_id <> by_name.eavs_row_id
  UNION ALL
  SELECT 'code', by_code.eavs_row_id, by_name.eavs_row_id
  FROM lines by_name JOIN lines by_code ON by_code.filed_year = by_name.filed_year AND by_code.state_code = by_name.state_code
    AND by_code.line_by_code = by_name.line_by_name
  WHERE by_code.eavs_row_id <> by_name.eavs_row_id
),
spreads AS (
  SELECT question, split_part(eavs_row_id, '|', 2) AS state_code, greatest(median(abs(size - usual_size)), 0.2) AS spread
  FROM survey_usual_numbers WHERE usual_size IS NOT NULL GROUP BY question, split_part(eavs_row_id, '|', 2)
),
scaled AS (
  SELECT numbers.eavs_row_id, numbers.question, numbers.size / spreads.spread AS size, numbers.usual_size / spreads.spread AS usual_size
  FROM spreads JOIN survey_usual_numbers numbers ON numbers.question = spreads.question
    AND split_part(numbers.eavs_row_id, '|', 2) = spreads.state_code
  WHERE numbers.usual_size IS NOT NULL AND numbers.above_zero
),
gains AS (
  SELECT other_rows.numbers_sorted_by, own.question, split_part(own.eavs_row_id, '|', 2) AS state_code,
    split_part(own.eavs_row_id, '|', 1) AS filed_year,
    least(abs(own.size - own.usual_size), 4) - least(abs(other.size - own.usual_size), 4) AS gain
  FROM other_rows JOIN scaled own ON own.eavs_row_id = other_rows.eavs_row_id
    JOIN scaled other ON other.eavs_row_id = other_rows.other_row_id AND other.question = own.question
  WHERE other.size <> own.size
),
found AS (
  SELECT question, state_code, filed_year, numbers_sorted_by, count(*) AS offices, sum(gain) / sqrt(count(*)) AS fit
  FROM gains GROUP BY question, state_code, filed_year, numbers_sorted_by
)
SELECT question, state_code AS "State_Abbr", CAST(filed_year AS BIGINT) AS "Year", numbers_sorted_by, offices, fit,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('list_in_one_order.', found.question) AND answer."State_Abbr" = found.state_code
      AND answer.years = found.filed_year
  ) AS answered
FROM found WHERE fit > 2
