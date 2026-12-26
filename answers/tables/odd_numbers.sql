-- Numbers of one office that stand out, for survey_unusual_numbers, which reads them more than once.
-- A 0 is compared with the surveys right before and after it in `lone_zeros`, and with other offices in `rare_zeros`.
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
