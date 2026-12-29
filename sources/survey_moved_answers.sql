-- The list of answers on another office's row, written out for each question.
WITH patterns AS (
  SELECT columns, unnest(string_to_array(columns, ';')) AS pattern FROM (SELECT DISTINCT columns FROM survey_moved_rows) lists
), named AS (
  -- `regist_*` names every question that starts with it. One with a `!` in front stays on its own row.
  SELECT p.columns, q.question
  FROM patterns p
  JOIN (SELECT DISTINCT question FROM survey_filed UNION SELECT DISTINCT question FROM survey_filed_words) q ON regexp_like(q.question, concat('^', replace(ltrim(p.pattern, '!'), '*', '.*'), '$'))
  GROUP BY p.columns, q.question
  HAVING NOT bool_or(starts_with(p.pattern, '!'))
), moves AS (
  SELECT n.question, own.line, other.line AS source_line
  FROM survey_moved_rows m
  JOIN named n ON n.columns = m.columns
  LEFT JOIN survey_offices own ON own.eavs_row_id = m.eavs_row_id
  LEFT JOIN survey_offices other ON other.eavs_row_id = m.numbers_are_on
)
SELECT m.question, m.line, m.source_line, d.question IS NOT NULL AS is_dropped
FROM moves m
LEFT JOIN moves d ON d.line IS NULL AND d.question = m.question AND d.source_line = m.line
WHERE m.line IS NOT NULL
