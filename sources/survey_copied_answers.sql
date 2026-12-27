-- Two rows of the survey with the same answers: two places in one year, one place in two years, or one place listed twice in a year.
-- Small towns often share small numbers, so two places are compared only where each is a whole county.
WITH answers AS (
  SELECT eavs_row_id, 'regist_tot' AS question, registered_voters AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'regist_actv', regist_actv FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'regist_inctv', regist_inctv FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_tot', remov_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_moved', remov_moved FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_death', remov_death FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_novote', remov_novote FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'confnotc_tot', confnotc_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'confnotc_udeliv', confnotc_udeliv FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'confnotc_unret', confnotc_unret FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'confnotc_nochange', confnotc_nochange FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_trans_tot', mail_trans_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_ret', mail_ret FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_count', mail_count FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_tot', ballots FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_ed', turnout_ed FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_ev', turnout_ev FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_mail', turnout_mail FROM survey_counts
),
usable AS (
  SELECT answers.eavs_row_id, counts."Year", counts."State_Abbr", counts.office_name, code.place_id, answers.question, answers.number
  FROM answers
  JOIN survey_counts counts ON counts.eavs_row_id = answers.eavs_row_id
  JOIN survey_place_codes code ON code.eavs_row_id = answers.eavs_row_id
  LEFT JOIN survey_corrections correction
    ON correction.level = 'row' AND correction.survey_row = regexp_replace(answers.eavs_row_id, '[|][0-9]+$', '')
   AND regexp_like(answers.question, correction.wrong_columns)
  WHERE answers.number >= 20 AND correction.survey_row IS NULL
),
-- One number that answers two questions, such as active and all registered voters, is one coincidence.
shared AS (
  SELECT one.eavs_row_id, other.eavs_row_id AS other_row_id, one."Year", other."Year" AS other_year, one."State_Abbr",
    one.place_id, one.office_name, other.office_name AS other_office_name, one.number
  FROM usable one
  JOIN usable other ON other."State_Abbr" = one."State_Abbr" AND other.question = one.question AND other.number = one.number
  WHERE (other."Year" = one."Year" AND other.place_id > one.place_id AND length(one.place_id) = 5 AND length(other.place_id) = 5)
     OR (other."Year" < one."Year" AND other.place_id = one.place_id)
     OR (other."Year" = one."Year" AND other.place_id = one.place_id AND other.eavs_row_id > one.eavs_row_id)
  GROUP BY one.eavs_row_id, other.eavs_row_id, one."Year", other."Year", one."State_Abbr", one.place_id, one.office_name, other.office_name, one.number
)
SELECT
  eavs_row_id, other_row_id, "Year", "State_Abbr", place_id, office_name, other_year, other_office_name,
  count(*) AS same_numbers,
  sum(log10(number)) AS digits,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'own_numbers' AND answer."State_Abbr" = shared."State_Abbr" AND answer.place_id = shared.place_id
      AND answer.years = CAST(shared."Year" AS VARCHAR)
  ) AS answered
FROM shared
GROUP BY eavs_row_id, other_row_id, "Year", "State_Abbr", place_id, office_name, other_year, other_office_name
HAVING count(*) >= 3
