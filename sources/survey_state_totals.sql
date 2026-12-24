-- How much of a state's total comes from offices whose own count is known to be wrong. A count that only
-- sits on another office's row still belongs in the total.
WITH answers AS (
  SELECT eavs_row_id, "Year", "State_Abbr", 'regist_tot' AS question, registered_voters AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'regist_actv' AS question, regist_actv AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'turnout_tot' AS question, ballots AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'turnout_ed' AS question, turnout_ed AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'turnout_ev' AS question, turnout_ev AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'turnout_mail' AS question, turnout_mail AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'pworker_tot' AS question, pworker_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'pworker_new' AS question, pworker_new AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_ret' AS question, mail_ret AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_count' AS question, mail_count AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_cure_tot' AS question, mail_cure_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_cure_count' AS question, mail_cure_count AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'remov_tot' AS question, remov_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'confnotc_tot' AS question, confnotc_tot AS number FROM survey_counts
),
wrong AS (
  SELECT survey_row, string_agg(wrong_columns, '|') AS wrong_columns FROM survey_corrections
  WHERE place_id <> "State_Abbr" AND NOT still_adds_up GROUP BY survey_row
),
left_out AS (
  SELECT "Year", "State_Abbr", string_agg(wrong_columns, '|') AS wrong_columns FROM survey_corrections
  WHERE place_id = "State_Abbr" GROUP BY "Year", "State_Abbr"
)
SELECT
  answers."Year",
  answers."State_Abbr",
  answers.question,
  count(*) AS offices,
  count(*) FILTER (WHERE wrong.survey_row IS NOT NULL) AS wrong_offices,
  CAST(sum(answers.number) AS BIGINT) AS total,
  CAST(coalesce(sum(answers.number) FILTER (WHERE wrong.survey_row IS NOT NULL), 0) AS BIGINT) AS wrong_total,
  coalesce(bool_or(regexp_like(answers.question, left_out.wrong_columns)), false) AS is_left_out
FROM answers
LEFT JOIN wrong ON wrong.survey_row = regexp_replace(answers.eavs_row_id, '[|][0-9]+$', '')
  AND regexp_like(answers.question, wrong.wrong_columns)
LEFT JOIN left_out ON left_out."Year" = answers."Year" AND left_out."State_Abbr" = answers."State_Abbr"
WHERE answers.number IS NOT NULL
GROUP BY answers."Year", answers."State_Abbr", answers.question
