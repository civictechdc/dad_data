-- Two questions whose answers a state should not give the same number for, or that count the same
-- voters. Each row adds up a state's offices that answered both, without the counts known to be wrong.
WITH answers AS (
  SELECT eavs_row_id, 'regist_tot' AS question, registered_voters AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'regist_actv', regist_actv FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'regist_inctv', regist_inctv FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_tot', remov_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_moved', remov_moved FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_novote', remov_novote FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'confnotc_tot', confnotc_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'confnotc_unret', confnotc_unret FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_trans_tot', mail_trans_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_ret', mail_ret FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_count', mail_count FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_tot', ballots FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_ed', turnout_ed FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_ev', turnout_ev FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_prov', turnout_prov FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_mail', turnout_mail FROM survey_counts
  -- Places that vote only by mail count their voters under one of two questions, or under both.
  UNION ALL
  SELECT eavs_row_id, 'all_mail_voters', CASE WHEN turnout_mail > coalesce(turnout_allmail, 0) THEN turnout_mail ELSE turnout_allmail END
  FROM survey_counts WHERE turnout_mail IS NOT NULL OR turnout_allmail > 0
),
usable AS (
  SELECT answers.eavs_row_id, answers.question, answers.number
  FROM answers
  LEFT JOIN survey_corrections correction
    ON correction.survey_row = regexp_replace(answers.eavs_row_id, '[|][0-9]+$', '')
   AND regexp_like(CASE WHEN answers.question = 'all_mail_voters' THEN 'turnout_mail' ELSE answers.question END, correction.wrong_columns)
  WHERE answers.number IS NOT NULL AND correction.survey_row IS NULL
),
pairs AS (
  SELECT question, other_question FROM (VALUES
    ('regist_inctv', 'remov_tot'), ('confnotc_tot', 'remov_tot'), ('confnotc_tot', 'remov_novote'),
    ('confnotc_tot', 'confnotc_unret'), ('remov_moved', 'remov_novote'),
    ('mail_trans_tot', 'mail_ret'), ('mail_trans_tot', 'mail_count'), ('mail_trans_tot', 'turnout_mail'),
    ('turnout_ed', 'turnout_ev'), ('turnout_ed', 'turnout_mail'), ('turnout_ev', 'turnout_mail'),
    ('turnout_tot', 'turnout_prov'), ('regist_tot', 'turnout_tot'),
    ('mail_count', 'all_mail_voters'), ('mail_ret', 'mail_count'), ('regist_actv', 'turnout_tot')
  ) v(question, other_question)
)
SELECT
  counts."Year",
  counts."State_Abbr",
  pairs.question,
  pairs.other_question,
  count(*) AS offices,
  -- Small counts can be equal by chance.
  count(*) FILTER (WHERE one.number > 20 AND other.number > 20) AS large_offices,
  count(*) FILTER (WHERE one.number > 20 AND one.number = other.number) AS same_offices,
  CAST(max(one.number) FILTER (WHERE one.number = other.number) AS BIGINT) AS largest_same,
  CAST(sum(one.number) AS BIGINT) AS total,
  CAST(sum(other.number) AS BIGINT) AS other_total,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'two_answers_fit.' || pairs.question || '.' || pairs.other_question AND answer."State_Abbr" = counts."State_Abbr"
      AND answer.years = CAST(counts."Year" AS VARCHAR)
  ) AS answered
FROM pairs
JOIN usable one ON one.question = pairs.question
JOIN usable other ON other.question = pairs.other_question AND other.eavs_row_id = one.eavs_row_id
JOIN survey_counts counts ON counts.eavs_row_id = one.eavs_row_id
GROUP BY counts."Year", counts."State_Abbr", pairs.question, pairs.other_question
