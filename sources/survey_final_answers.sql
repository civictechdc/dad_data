-- Each answer on the row of the office that gave it: the government's file with the changes in `survey_put_right`.
SELECT f.question, f.line, CASE WHEN p.line IS NULL THEN f.number ELSE p.number END AS answer
FROM survey_put_right p
RIGHT JOIN survey_filed f ON f.question = p.question AND f.line = p.line
WHERE p.line IS NULL OR p.number IS NOT NULL
UNION ALL
SELECT p.question, p.line, p.number
FROM survey_put_right p
WHERE p.filed_number IS NULL
