-- Numbers that another section of the survey confirms: voters by mail are as many as the mail ballots counted, voters abroad as many as
-- the overseas ballots counted, and the ballots that came back are exactly the counted and the rejected ones. Two answers that agree
-- to the last ballot are hardly both wrong by chance, so a correction may not name only one of them.
WITH questions (question, confirmed_by, rejected, limit_question) AS (
  VALUES ('turnout_mail', 'mail_count', NULL, 'mail_ret'), ('mail_count', 'turnout_mail', NULL, 'mail_ret'), ('mail_ret', 'mail_count', 'mail_rej_tot', 'mail_trans_tot'),
    ('turnout_uocava', 'count_tot', NULL, 'retrn_tot'), ('count_tot', 'turnout_uocava', NULL, 'retrn_tot'), ('retrn_tot', 'count_tot', 'rej_tot', 'trans_tot')
),
answers AS (
  SELECT numbers.eavs_row_id, numbers.question, numbers.number, unmarked.eavs_row_id IS NULL AS is_marked
  FROM survey_numbers numbers
  LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = numbers.eavs_row_id AND unmarked.question = numbers.question
  WHERE numbers.question IN (SELECT question FROM questions UNION SELECT limit_question FROM questions UNION SELECT rejected FROM questions WHERE rejected IS NOT NULL)
)
SELECT answer.eavs_row_id, answer.question, split_part(answer.eavs_row_id, '|', 2) AS "State_Abbr", CAST(split_part(answer.eavs_row_id, '|', 1) AS BIGINT) AS "Year",
  split_part(answer.eavs_row_id, '|', 4) AS office_name, answer.number, questions.confirmed_by, answer.is_marked,
  EXISTS (
    SELECT 1 FROM survey_answers reason
    WHERE reason.rule = concat('confirmed_number.', answer.question) AND reason."State_Abbr" = split_part(answer.eavs_row_id, '|', 2)
      AND reason.years = split_part(answer.eavs_row_id, '|', 1) AND reason.place_id IN ('all', code.place_id)
  ) AS answered
FROM questions JOIN answers answer ON answer.question = questions.question
JOIN answers other ON other.eavs_row_id = answer.eavs_row_id AND other.question = questions.confirmed_by
-- More can't be counted than came back, or come back than were sent. Otherwise both numbers are in doubt.
JOIN answers at_most ON at_most.eavs_row_id = answer.eavs_row_id AND at_most.question = questions.limit_question
LEFT JOIN answers rejected ON rejected.eavs_row_id = answer.eavs_row_id AND rejected.question = questions.rejected
LEFT JOIN survey_place_codes code ON code.eavs_row_id = answer.eavs_row_id
-- Fewer than five can agree by chance. A number that is marked itself confirms nothing.
WHERE answer.number >= 5 AND other.number > 0 AND answer.number = other.number + coalesce(rejected.number, 0) AND answer.number <= at_most.number
  AND NOT other.is_marked AND NOT coalesce(rejected.is_marked, FALSE) AND NOT (at_most.is_marked AND questions.rejected IS NULL)
