-- Each pair is a count and the total it belongs to, by the survey's own names.
WITH pairs AS (
  SELECT eavs_row_id, 'turnout_ed' AS part, turnout_ed AS part_count, 'turnout_tot' AS whole, ballots AS whole_count FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_ev', turnout_ev, 'turnout_tot', ballots FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_mail', turnout_mail, 'turnout_tot', ballots FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_allmail', turnout_allmail, 'turnout_tot', ballots FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_uocava', turnout_uocava, 'turnout_tot', ballots FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_prov', turnout_prov, 'turnout_tot', ballots FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'turnout_tot', ballots, 'regist_tot', registered_voters FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'regist_actv', regist_actv, 'regist_tot', registered_voters FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'regist_inctv', regist_inctv, 'regist_tot', registered_voters FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_tot', remov_tot, 'regist_tot', registered_voters FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'confnotc_tot', confnotc_tot, 'regist_tot', registered_voters FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_moved', remov_moved, 'remov_tot', remov_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_death', remov_death, 'remov_tot', remov_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_convic', remov_convic, 'remov_tot', remov_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'remov_novote', remov_novote, 'remov_tot', remov_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'confnotc_udeliv', confnotc_udeliv, 'confnotc_tot', confnotc_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'confnotc_unret', confnotc_unret, 'confnotc_tot', confnotc_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'confnotc_nochange', confnotc_nochange, 'confnotc_tot', confnotc_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'confnotc_update', confnotc_update, 'confnotc_tot', confnotc_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_ret', mail_ret, 'mail_trans_tot', mail_trans_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_count', mail_count, 'mail_ret', mail_ret FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_rej_tot', mail_rej_tot, 'mail_ret', mail_ret FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_cure_tot', mail_cure_tot, 'mail_ret', mail_ret FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_rej_late', mail_rej_late, 'mail_rej_tot', mail_rej_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_rej_novotersign', mail_rej_novotersign, 'mail_rej_tot', mail_rej_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_rej_nomatchsign', mail_rej_nomatchsign, 'mail_rej_tot', mail_rej_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_cure_count', mail_cure_count, 'mail_cure_tot', mail_cure_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'mail_cure_rej', mail_cure_rej, 'mail_cure_tot', mail_cure_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'prov_countfull', prov_countfull, 'prov_tot', prov_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'prov_countpart', prov_countpart, 'prov_tot', prov_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'prov_rej', prov_rej, 'prov_tot', prov_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'pworker_ed', pworker_ed, 'pworker_tot', pworker_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'pworker_ev', pworker_ev, 'pworker_tot', pworker_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'pworker_new', pworker_new, 'pworker_tot', pworker_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'pollplace_ed_tot', pollplace_ed_tot, 'pollplace_tot', pollplace_tot FROM survey_counts
  UNION ALL SELECT eavs_row_id, 'pollplace_ev_tot', pollplace_ev_tot, 'pollplace_tot', pollplace_tot FROM survey_counts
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
