-- Each pair is a count and the total it belongs to, by the survey's own names.
WITH pairs AS (
  SELECT eavs_row_id, 'turnout_ed' AS part, turnout_ed AS part_count, 'turnout_tot' AS whole, ballots AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'turnout_ev' AS part, turnout_ev AS part_count, 'turnout_tot' AS whole, ballots AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'turnout_mail' AS part, turnout_mail AS part_count, 'turnout_tot' AS whole, ballots AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'turnout_allmail' AS part, turnout_allmail AS part_count, 'turnout_tot' AS whole, ballots AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'turnout_uocava' AS part, turnout_uocava AS part_count, 'turnout_tot' AS whole, ballots AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'turnout_prov' AS part, turnout_prov AS part_count, 'turnout_tot' AS whole, ballots AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'turnout_tot' AS part, ballots AS part_count, 'regist_tot' AS whole, registered_voters AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'regist_actv' AS part, regist_actv AS part_count, 'regist_tot' AS whole, registered_voters AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'regist_inctv' AS part, regist_inctv AS part_count, 'regist_tot' AS whole, registered_voters AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'remov_tot' AS part, remov_tot AS part_count, 'regist_tot' AS whole, registered_voters AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'confnotc_tot' AS part, confnotc_tot AS part_count, 'regist_tot' AS whole, registered_voters AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'remov_moved' AS part, remov_moved AS part_count, 'remov_tot' AS whole, remov_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'remov_death' AS part, remov_death AS part_count, 'remov_tot' AS whole, remov_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'remov_convic' AS part, remov_convic AS part_count, 'remov_tot' AS whole, remov_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'remov_novote' AS part, remov_novote AS part_count, 'remov_tot' AS whole, remov_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'confnotc_udeliv' AS part, confnotc_udeliv AS part_count, 'confnotc_tot' AS whole, confnotc_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'confnotc_unret' AS part, confnotc_unret AS part_count, 'confnotc_tot' AS whole, confnotc_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'confnotc_nochange' AS part, confnotc_nochange AS part_count, 'confnotc_tot' AS whole, confnotc_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'confnotc_update' AS part, confnotc_update AS part_count, 'confnotc_tot' AS whole, confnotc_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'mail_ret' AS part, mail_ret AS part_count, 'mail_trans_tot' AS whole, mail_trans_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'mail_count' AS part, mail_count AS part_count, 'mail_ret' AS whole, mail_ret AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'mail_rej_tot' AS part, mail_rej_tot AS part_count, 'mail_ret' AS whole, mail_ret AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'mail_cure_tot' AS part, mail_cure_tot AS part_count, 'mail_ret' AS whole, mail_ret AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'mail_rej_late' AS part, mail_rej_late AS part_count, 'mail_rej_tot' AS whole, mail_rej_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'mail_rej_novotersign' AS part, mail_rej_novotersign AS part_count, 'mail_rej_tot' AS whole, mail_rej_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'mail_rej_nomatchsign' AS part, mail_rej_nomatchsign AS part_count, 'mail_rej_tot' AS whole, mail_rej_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'mail_cure_count' AS part, mail_cure_count AS part_count, 'mail_cure_tot' AS whole, mail_cure_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'mail_cure_rej' AS part, mail_cure_rej AS part_count, 'mail_cure_tot' AS whole, mail_cure_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'prov_countfull' AS part, prov_countfull AS part_count, 'prov_tot' AS whole, prov_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'prov_countpart' AS part, prov_countpart AS part_count, 'prov_tot' AS whole, prov_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'prov_rej' AS part, prov_rej AS part_count, 'prov_tot' AS whole, prov_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'pworker_ed' AS part, pworker_ed AS part_count, 'pworker_tot' AS whole, pworker_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'pworker_ev' AS part, pworker_ev AS part_count, 'pworker_tot' AS whole, pworker_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'pworker_new' AS part, pworker_new AS part_count, 'pworker_tot' AS whole, pworker_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'pollplace_ed_tot' AS part, pollplace_ed_tot AS part_count, 'pollplace_tot' AS whole, pollplace_tot AS whole_count FROM survey_counts
  UNION ALL
  SELECT eavs_row_id, 'pollplace_ev_tot' AS part, pollplace_ev_tot AS part_count, 'pollplace_tot' AS whole, pollplace_tot AS whole_count FROM survey_counts
)
SELECT
  pairs.eavs_row_id,
  pairs.part,
  pairs.whole,
  counts."Year",
  counts."State_Abbr",
  counts.office_name,
  pairs.part_count,
  pairs.whole_count,
  EXISTS (
    SELECT 1 FROM survey_corrections correction
    WHERE correction.survey_row = regexp_replace(pairs.eavs_row_id, '[|][0-9]+$', '')
      AND (regexp_like(pairs.part, correction.wrong_columns) OR regexp_like(pairs.whole, correction.wrong_columns))
  ) OR EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'parts_fit' AND answer."State_Abbr" = counts."State_Abbr"
      AND answer.years = CAST(counts."Year" AS VARCHAR)
      AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM pairs
JOIN survey_counts counts ON counts.eavs_row_id = pairs.eavs_row_id
LEFT JOIN survey_place_codes code ON code.eavs_row_id = pairs.eavs_row_id
WHERE pairs.part_count > pairs.whole_count AND pairs.whole_count > 0
