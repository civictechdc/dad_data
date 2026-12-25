-- Two offices, at most six lines apart in a list, that each have numbers like the other's in other years,
-- over all their questions or in one section of the survey.
WITH offices AS (
  SELECT eavs_row_id, split_part(eavs_row_id, '|', 1) AS filed_year, split_part(eavs_row_id, '|', 2) AS state_code,
    split_part(eavs_row_id, '|', 3) AS office_code, split_part(eavs_row_id, '|', 4) AS office_name,
    row_number() OVER (ORDER BY eavs_row_id) AS office_number
  FROM survey_place_codes WHERE split_part(eavs_row_id, '|', 5) = '1'
),
-- How far an office usually is from its other years: a question that jumps around proves less.
spreads AS (
  SELECT question, split_part(question, '_', 1) AS section, split_part(eavs_row_id, '|', 2) AS state_code, greatest(median(abs(size - usual_size)), 0.25) AS spread,
    row_number() OVER (ORDER BY question, split_part(eavs_row_id, '|', 2)) AS question_number
  FROM survey_usual_numbers WHERE usual_size IS NOT NULL GROUP BY question, split_part(eavs_row_id, '|', 2)
),
scaled AS (
  SELECT offices.office_number, spreads.question_number, spreads.section, numbers.size / spreads.spread AS size, numbers.usual_size / spreads.spread AS usual_size
  FROM offices JOIN survey_usual_numbers numbers ON numbers.eavs_row_id = offices.eavs_row_id
    JOIN spreads ON spreads.question = numbers.question AND spreads.state_code = offices.state_code
  WHERE numbers.usual_size IS NOT NULL AND numbers.above_zero
),
lists AS (
  SELECT 'name' AS sorted_by, filed_year, state_code, office_number,
    row_number() OVER (PARTITION BY filed_year, state_code ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code) AS line
  FROM offices
  UNION ALL
  SELECT 'code', filed_year, state_code, office_number, row_number() OVER (PARTITION BY filed_year, state_code ORDER BY office_code, office_name)
  FROM offices
),
steps AS (SELECT * FROM (VALUES (1), (2), (3), (4), (5), (6)) AS list (step)),
wanted AS (SELECT sorted_by, filed_year, state_code, office_number, line + step AS other_line FROM lists CROSS JOIN steps),
pairs AS (
  SELECT DISTINCT least(wanted.office_number, lists.office_number) AS office_number, greatest(wanted.office_number, lists.office_number) AS other_number
  FROM wanted JOIN lists ON lists.sorted_by = wanted.sorted_by AND lists.filed_year = wanted.filed_year
    AND lists.state_code = wanted.state_code AND lists.line = wanted.other_line
),
-- One office gains at most 4 on a question, and nothing where both have the same number.
gains AS (
  SELECT pairs.office_number, pairs.other_number, one.section,
    least(abs(one.size - one.usual_size), 4) - least(abs(other.size - one.usual_size), 4) AS gain,
    least(abs(other.size - other.usual_size), 4) - least(abs(one.size - other.usual_size), 4) AS other_gain
  FROM pairs JOIN scaled one ON one.office_number = pairs.office_number
    JOIN scaled other ON other.office_number = pairs.other_number AND other.question_number = one.question_number
  WHERE one.size <> other.size
),
by_section AS (
  SELECT office_number, other_number, section, count(*) AS questions, sum(gain) AS gain, sum(other_gain) AS other_gain
  FROM gains GROUP BY office_number, other_number, section
),
found AS (
  SELECT office_number, other_number, 'all' AS section, sum(questions) AS questions,
    sum(gain) / sqrt(sum(questions)) AS fit, sum(other_gain) / sqrt(sum(questions)) AS other_fit
  FROM by_section GROUP BY office_number, other_number
  UNION ALL
  SELECT office_number, other_number, section, questions, gain / sqrt(questions), other_gain / sqrt(questions)
  FROM by_section WHERE questions >= 5
)
SELECT one.eavs_row_id, other.eavs_row_id AS other_row_id, found.section, CAST(found.questions AS BIGINT) AS questions, found.fit, found.other_fit,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'offices_have_not_traded' AND answer."State_Abbr" = one.state_code
      AND answer.years = one.filed_year AND answer.place_id = one.office_code
  ) AS answered
FROM found JOIN offices one ON one.office_number = found.office_number
  JOIN offices other ON other.office_number = found.other_number
WHERE least(found.fit, found.other_fit) > 2
