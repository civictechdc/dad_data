-- Every answer that is a number. An answer below 0 is a code for why there is none.
SELECT o.eavs_row_id, a.question, a.answer AS number
FROM survey_offices o
JOIN survey_final_answers a ON a.line = o.line
WHERE a.answer >= 0
