-- Two offices, at most six lines apart in a list, that each have numbers like the other's in other years,
-- over all their questions or in one section of the survey. Polling places, precincts, their workers and drop boxes are one section:
-- apart, they have too few questions each to prove anything.
-- Voters and ballots hardly change from one survey to the next, so one of those is proof enough if each number is far
-- closer to the other's and the rest of its section doesn't speak against it.
WITH offices AS (
  SELECT eavs_row_id, split_part(eavs_row_id, '|', 1) AS filed_year, split_part(eavs_row_id, '|', 2) AS state_code,
    split_part(eavs_row_id, '|', 3) AS office_code, split_part(eavs_row_id, '|', 4) AS office_name,
    row_number() OVER (ORDER BY eavs_row_id) AS office_number
  FROM survey_place_codes WHERE split_part(eavs_row_id, '|', 5) = '1'
),
-- How far an office usually is from its other years: a question that jumps around proves less.
spreads AS (
  SELECT question, split_part(eavs_row_id, '|', 2) AS state_code,
    CASE WHEN regexp_like(question, '^(pollplace|precinct|pworker|dropbox)') THEN 'polling' ELSE split_part(question, '_', 1) END AS section,
    greatest(median(abs(size - usual_size)), 0.25) AS spread,
    question IN ('regist_tot', 'regist_actv', 'turnout_tot') AS changes_little,
    row_number() OVER (ORDER BY question, split_part(eavs_row_id, '|', 2)) AS question_number
  FROM survey_usual_numbers WHERE usual_size IS NOT NULL GROUP BY question, split_part(eavs_row_id, '|', 2)
),
scaled AS (
  SELECT offices.office_number, spreads.question_number, spreads.section, spreads.changes_little, numbers.size / spreads.spread AS size, numbers.usual_size / spreads.spread AS usual_size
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
-- The numbers of each pair's first office. Tens of millions of rows, so the next join reads them once and keeps only the other office's.
first AS (
  SELECT pairs.office_number, pairs.other_number, one.question_number, one.size, one.usual_size
  FROM pairs JOIN scaled one ON one.office_number = pairs.office_number
),
-- One office gains at most 4 on a question, and nothing where both have the same number.
gains AS (
  SELECT one.office_number, one.other_number, other.section,
    least(abs(one.size - one.usual_size), 4) - least(abs(other.size - one.usual_size), 4) AS gain,
    least(abs(other.size - other.usual_size), 4) - least(abs(one.size - other.usual_size), 4) AS other_gain,
    other.changes_little AND abs(one.size - other.size) > 1 AND abs(one.size - one.usual_size) > 4 * abs(other.size - one.usual_size)
      AND abs(other.size - other.usual_size) > 4 * abs(one.size - other.usual_size) AS proves_a_trade
  FROM scaled other JOIN first one ON one.other_number = other.office_number AND one.question_number = other.question_number
  WHERE one.size <> other.size
),
by_section AS (
  SELECT office_number, other_number, section, count(*) AS questions, sum(gain) AS gain, sum(other_gain) AS other_gain, bool_or(proves_a_trade) AS by_one_question
  FROM gains GROUP BY office_number, other_number, section
),
-- All questions together and each section, in one pass.
found AS (
  SELECT office_number, other_number, coalesce(section, 'all') AS section, sum(questions) AS questions,
    sum(gain) / sqrt(sum(questions)) AS fit, sum(other_gain) / sqrt(sum(questions)) AS other_fit, bool_or(by_one_question) AND section IS NOT NULL AS by_one_question
  FROM by_section GROUP BY GROUPING SETS ((office_number, other_number), (office_number, other_number, section))
  HAVING section IS NULL OR sum(questions) >= 5 OR bool_or(by_one_question)
)
SELECT one.eavs_row_id, other.eavs_row_id AS other_row_id, found.section, CAST(found.questions AS BIGINT) AS questions, found.fit, found.other_fit, found.by_one_question,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'offices_have_not_traded' AND answer."State_Abbr" = one.state_code
      AND answer.years = one.filed_year AND answer.place_id = one.office_code
  ) AS answered
FROM found JOIN offices one ON one.office_number = found.office_number
  JOIN offices other ON other.office_number = found.other_number
WHERE least(found.fit, found.other_fit) > 2
