-- Each answer in words, on the row of the office that gave it. `survey_moved_answers` says which ones stand on another row.
WITH placed AS (
  SELECT f.question, f.line, f.words
  FROM survey_moved_answers m
  RIGHT JOIN survey_filed_words f ON f.question = m.question AND f.line = m.line
  WHERE m.line IS NULL
  UNION ALL
  SELECT m.question, m.line, f.words
  FROM survey_moved_answers m
  JOIN survey_filed_words f ON f.question = m.question AND f.line = m.source_line
)
SELECT question, line, words FROM placed WHERE NOT says_no_answer(words)
