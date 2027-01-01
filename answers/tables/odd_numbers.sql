-- Numbers of one office that stand out, for survey_unusual_numbers, which reads them more than once.
-- A 0 is compared with the surveys right before and after it in `lone_zeros`, and with other offices in `rare_zeros`.
-- `numbers_above_total` compares a number with the office's own other answers.
SELECT * FROM far_numbers
UNION ALL
SELECT z.eavs_row_id, z.question, z."Year", z."State_Abbr", z.place_id, z.place_name, 0, NULL, NULL, NULL, NULL, 'zero_unlike_other_surveys', z.evidence
FROM lone_zeros z
LEFT JOIN far_numbers f ON f.eavs_row_id = z.eavs_row_id AND f.question = z.question
WHERE f.question IS NULL
UNION ALL
SELECT z.eavs_row_id, z.question, z."Year", z."State_Abbr", z.place_id, z.place_name, 0, NULL, NULL, NULL, NULL, 'zero_unlike_similar_offices', z.evidence
FROM rare_zeros z
LEFT JOIN far_numbers f ON f.eavs_row_id = z.eavs_row_id AND f.question = z.question
LEFT JOIN lone_zeros l ON l.eavs_row_id = z.eavs_row_id AND l.question = z.question
WHERE f.question IS NULL AND l.question IS NULL
UNION ALL
-- survey_unusual_numbers says which other answer they don't fit.
SELECT a.eavs_row_id, a.question, a."Year", a."State_Abbr", a.place_id, a.place_name, a.number, NULL, NULL, NULL, NULL, 'contradicted_by_own_answers', NULL
FROM numbers_above_total a
LEFT JOIN far_numbers f ON f.eavs_row_id = a.eavs_row_id AND f.question = a.question
LEFT JOIN lone_zeros l ON l.eavs_row_id = a.eavs_row_id AND l.question = a.question
LEFT JOIN rare_zeros r ON r.eavs_row_id = a.eavs_row_id AND r.question = a.question
WHERE f.question IS NULL AND l.question IS NULL AND r.question IS NULL
