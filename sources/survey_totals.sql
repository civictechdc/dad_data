-- How much of a state's or county's total comes from offices whose own count is known to be wrong. A count
-- that only sits on another office's row still belongs in the total, and so does one that the state's own
-- count takes the place of. A wrong count can be far too low, so it is also compared with what its office usually gives.
WITH answers AS (
  -- The questions that the public tables add up. A test compares them with answers/sources.json.
  SELECT eavs_row_id, CAST(split_part(eavs_row_id, '|', 1) AS BIGINT) AS "Year", split_part(eavs_row_id, '|', 2) AS "State_Abbr", question, number
  FROM survey_numbers WHERE number >= 0 AND question IN (
      'drenovvpat_use', 'epb_use', 'turnout_tot', 'regist_tot', 'regist_actv', 'mail_trans_tot', 'trans_tot',
      'retrn_tot', 'count_tot', 'rej_tot', 'rej_late_tot', 'rej_sign_tot', 'rej_postmark_tot', 'rej_oth_tot',
      'fpca_tot', 'fpca_rej_tot', 'fwab_rec_tot', 'fwab_count_tot', 'fwab_rej_tot', 'sdr_tot', 'sdr_ed', 'sdr_noed',
      'turnout_mail', 'mail_ret', 'mail_cure_tot', 'mail_cure_count', 'mail_cure_rej', 'confnotc_tot',
      'confnotc_udeliv', 'confnotc_unret', 'confnotc_nochange', 'confnotc_update', 'confnotc_invalid',
      'confrsn_undeliv', 'confrsn_moved', 'confrsn_novote', 'confrsn_convic', 'confrsn_voterreq', 'confrsn_incomp',
      'confrsn_death', 'confrsn_license', 'confrsn_nocontct', 'confrsn_routine', 'confrsn_duplicate', 'confrsn_oth1',
      'confrsn_oth2', 'confrsn_oth3', 'dropbox_tot', 'dropbox_ed_tot', 'dropbox_ev_tot', 'mail_ret_dropbox_tot',
      'turnout_ed', 'turnout_ev', 'pworker_tot', 'pworker_ed', 'pworker_ev', 'pworker_new', 'precinct_tot',
      'mail_count', 'mail_rej_tot', 'mail_rej_late', 'mail_rej_novotersign', 'mail_rej_nomatchsign', 'regist_inctv',
      'remov_tot', 'remov_moved', 'remov_death', 'remov_convic', 'remov_novote', 'prov_tot', 'prov_rej',
      'pollplace_ed_tot', 'pollplace_tot', 'reg_tot', 'reg_valid', 'reg_updt', 'reg_rej', 'prov_countfull',
      'prov_countpart', 'prov_oth', 'mail_inperprov', 'mail_undel', 'mail_spoil', 'mail_unret', 'mail_rej_postmark',
      'mail_rej_nowitnsign', 'mail_rej_unofenvel', 'mail_rej_missballot', 'mail_rej_nosecrenvel',
      'mail_rej_multballot', 'mail_rej_unsealenvel', 'mail_rej_noaddress', 'mail_rej_noreqdoc', 'mail_rej_noeosign',
      'turnout_allmail', 'pollplace_ev_tot'
  )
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
judged AS (
  SELECT answers.eavs_row_id, answers."Year", answers."State_Abbr", coalesce(code.county_fips_2022, city.county_fips_2022) AS county_fips_2022, answers.question, answers.number,
    wrong.survey_row IS NOT NULL AND CASE answers.question WHEN 'turnout_tot' THEN NOT wrong.has_official_ballots
      WHEN 'mail_rej_tot' THEN NOT wrong.has_official_mail_rejected ELSE true END AS is_wrong
  FROM answers
  JOIN survey_place_codes code ON code.eavs_row_id = answers.eavs_row_id
  LEFT JOIN split_cities city ON city.place_id = code.place_id AND city.is_main
  LEFT JOIN wrong ON wrong.survey_row = regexp_replace(answers.eavs_row_id, '[|][0-9]+$', '')
    AND regexp_like(answers.question, wrong.wrong_columns)
  WHERE answers.number IS NOT NULL
),
marked AS (
  SELECT judged.*, CASE WHEN judged.is_wrong THEN greatest((judged.number + 0.5) * exp(usual.usual_size - usual.size) - 0.5 - judged.number, 0) END AS missing
  FROM judged LEFT JOIN survey_usual_numbers usual ON usual.eavs_row_id = judged.eavs_row_id AND usual.question = judged.question
),
totals AS (
  SELECT "Year", "State_Abbr", "State_Abbr" AS place_id, question, number, is_wrong, missing FROM marked
  UNION ALL
  SELECT "Year", "State_Abbr", county_fips_2022, question, number, is_wrong, missing FROM marked WHERE county_fips_2022 IS NOT NULL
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
  CAST(coalesce(sum(totals.missing), 0) AS BIGINT) AS missing_total,
  coalesce(bool_or(regexp_like(totals.question, left_out.wrong_columns)), false) AS is_left_out
FROM totals
LEFT JOIN left_out ON left_out."Year" = totals."Year" AND left_out.place_id = totals.place_id
GROUP BY totals."Year", totals.place_id, totals.question, totals."State_Abbr"
