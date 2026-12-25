-- How much of a state's or county's total comes from offices whose own count is known to be wrong. A count
-- that only sits on another office's row still belongs in the total, and so does one that the state's own
-- count takes the place of.
WITH answers AS (
  SELECT eavs_row_id, "Year", "State_Abbr", 'regist_tot' AS question, registered_voters AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'turnout_tot' AS question, ballots AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'turnout_ed' AS question, turnout_ed AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'turnout_ev' AS question, turnout_ev AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'turnout_mail' AS question, turnout_mail AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'turnout_allmail' AS question, turnout_allmail AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'turnout_uocava' AS question, turnout_uocava AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'turnout_prov' AS question, turnout_prov AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'regist_actv' AS question, regist_actv AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'regist_inctv' AS question, regist_inctv AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'remov_tot' AS question, remov_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'remov_moved' AS question, remov_moved AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'remov_death' AS question, remov_death AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'remov_convic' AS question, remov_convic AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'remov_novote' AS question, remov_novote AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'confnotc_tot' AS question, confnotc_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'confnotc_udeliv' AS question, confnotc_udeliv AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'confnotc_unret' AS question, confnotc_unret AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'confnotc_nochange' AS question, confnotc_nochange AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'confnotc_update' AS question, confnotc_update AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_trans_tot' AS question, mail_trans_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_ret' AS question, mail_ret AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_count' AS question, mail_count AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_rej_tot' AS question, mail_rej_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_rej_late' AS question, mail_rej_late AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_rej_novotersign' AS question, mail_rej_novotersign AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_rej_nomatchsign' AS question, mail_rej_nomatchsign AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_cure_tot' AS question, mail_cure_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_cure_count' AS question, mail_cure_count AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'mail_cure_rej' AS question, mail_cure_rej AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'prov_tot' AS question, prov_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'prov_countfull' AS question, prov_countfull AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'prov_countpart' AS question, prov_countpart AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'prov_rej' AS question, prov_rej AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'pworker_tot' AS question, pworker_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'pworker_ed' AS question, pworker_ed AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'pworker_ev' AS question, pworker_ev AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'pworker_new' AS question, pworker_new AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'pollplace_tot' AS question, pollplace_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'pollplace_ed_tot' AS question, pollplace_ed_tot AS number FROM survey_counts
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", 'pollplace_ev_tot' AS question, pollplace_ev_tot AS number FROM survey_counts
),
wrong AS (
  SELECT survey_row, string_agg(wrong_columns, '|') AS wrong_columns,
    bool_or(official_ballots IS NOT NULL) AS has_official_ballots,
    bool_or(official_mail_rejected IS NOT NULL) AS has_official_mail_rejected
  FROM survey_corrections WHERE level = 'row' AND NOT still_adds_up GROUP BY survey_row
),
left_out AS (
  SELECT "Year", place_id, string_agg(wrong_columns, '|') AS wrong_columns FROM survey_corrections
  WHERE length(place_id) IN (2, 5) GROUP BY "Year", place_id
),
marked AS (
  SELECT answers."Year", answers."State_Abbr", coalesce(code.county_fips_2022, city.county_fips_2022) AS county_fips_2022, answers.question, answers.number,
    wrong.survey_row IS NOT NULL AND CASE answers.question WHEN 'turnout_tot' THEN NOT wrong.has_official_ballots
      WHEN 'mail_rej_tot' THEN NOT wrong.has_official_mail_rejected ELSE true END AS is_wrong
  FROM answers
  JOIN survey_place_codes code ON code.eavs_row_id = answers.eavs_row_id
  LEFT JOIN split_cities city ON city.place_id = code.place_id AND city.is_main
  LEFT JOIN wrong ON wrong.survey_row = regexp_replace(answers.eavs_row_id, '[|][0-9]+$', '')
    AND regexp_like(answers.question, wrong.wrong_columns)
  WHERE answers.number IS NOT NULL
),
totals AS (
  SELECT "Year", "State_Abbr", "State_Abbr" AS place_id, question, number, is_wrong FROM marked
  UNION ALL
  SELECT "Year", "State_Abbr", county_fips_2022, question, number, is_wrong FROM marked WHERE county_fips_2022 IS NOT NULL
)
SELECT
  totals."Year",
  totals.place_id,
  totals.question,
  totals."State_Abbr",
  count(*) AS offices,
  count(*) FILTER (WHERE totals.is_wrong) AS wrong_offices,
  CAST(sum(totals.number) AS BIGINT) AS total,
  CAST(coalesce(sum(totals.number) FILTER (WHERE totals.is_wrong), 0) AS BIGINT) AS wrong_total,
  coalesce(bool_or(regexp_like(totals.question, left_out.wrong_columns)), false) AS is_left_out
FROM totals
LEFT JOIN left_out ON left_out."Year" = totals."Year" AND left_out.place_id = totals.place_id
GROUP BY totals."Year", totals.place_id, totals.question, totals."State_Abbr"
