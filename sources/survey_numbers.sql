-- Every answer that is a number, keeping non-sentinel negative counts so checks and corrections flag them.
-- Only known EAVS missing-value codes (-66, -77, -88, -99, -99999) represent "no answer".
SELECT o.eavs_row_id, a.question, a.answer AS number
FROM survey_offices o
JOIN survey_final_answers a ON a.line = o.line
WHERE a.answer >= 0 OR a.answer NOT IN (-66, -77, -88, -99, -99999)
