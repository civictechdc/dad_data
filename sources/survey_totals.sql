-- How much of a state's or county's total comes from offices whose own count is known to be wrong. A count
-- that only sits on another office's row still belongs in the state's total. It belongs in the county's too
-- where all offices that traded lie in that county. So does a count that the state's own count takes the place
-- of. A wrong count can be far too low, so it is also compared with what its office usually gives.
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
offices AS (
  SELECT code.eavs_row_id, regexp_replace(code.eavs_row_id, '[|][0-9]+$', '') AS survey_row, coalesce(code.county_fips_2022, city.county_fips_2022) AS county_fips_2022
  FROM survey_place_codes code LEFT JOIN split_cities city ON city.place_id = code.place_id AND city.is_main
),
traded_in_county AS (
  SELECT correction.erratum_id, correction."Year"
  FROM survey_corrections correction JOIN offices ON offices.survey_row = correction.survey_row
  WHERE correction.level = 'row' AND correction.still_adds_up
  GROUP BY correction.erratum_id, correction."Year"
  HAVING count(DISTINCT offices.survey_row) > 1 AND count(offices.county_fips_2022) = count(*) AND count(DISTINCT offices.county_fips_2022) = 1
),
wrong AS (
  SELECT correction.survey_row,
    string_agg(correction.wrong_columns, '|') FILTER (WHERE NOT correction.still_adds_up) AS wrong_in_state,
    string_agg(correction.wrong_columns, '|') FILTER (WHERE NOT correction.still_adds_up OR trade.erratum_id IS NULL) AS wrong_in_county,
    bool_or(correction.still_adds_up) FILTER (WHERE trade.erratum_id IS NULL) AS has_cross_county_trade,
    bool_or(correction.official_ballots IS NOT NULL) AS has_official_ballots,
    bool_or(correction.official_mail_rejected IS NOT NULL) AS has_official_mail_rejected
  FROM survey_corrections correction
  LEFT JOIN traded_in_county trade ON trade.erratum_id = correction.erratum_id AND trade."Year" = correction."Year"
  WHERE correction.level = 'row' GROUP BY correction.survey_row
),
left_out AS (
  SELECT "Year", place_id, string_agg(wrong_columns, '|') AS wrong_columns FROM survey_corrections
  WHERE level IN ('county_total', 'state_total') GROUP BY "Year", place_id
),
judged AS (
  SELECT answers.eavs_row_id, answers."Year", answers."State_Abbr", offices.county_fips_2022, answers.question, answers.number,
    CASE answers.question WHEN 'turnout_tot' THEN coalesce(wrong.has_official_ballots, false)
      WHEN 'mail_rej_tot' THEN coalesce(wrong.has_official_mail_rejected, false) ELSE false END AS has_official_count,
    coalesce(regexp_like(answers.question, wrong.wrong_in_state), false) AS wrong_in_state,
    coalesce(regexp_like(answers.question, wrong.wrong_in_county), false) AS wrong_in_county,
    coalesce(wrong.has_cross_county_trade, false) AS is_cross_county_trade
  FROM answers
  JOIN offices ON offices.eavs_row_id = answers.eavs_row_id
  LEFT JOIN wrong ON wrong.survey_row = offices.survey_row
  WHERE answers.number IS NOT NULL
),
parts AS (
  SELECT eavs_row_id, "Year", "State_Abbr", "State_Abbr" AS place_id, question, number, wrong_in_state AND NOT has_official_count AS is_wrong, false AS is_cross_county_trade FROM judged
  UNION ALL
  SELECT eavs_row_id, "Year", "State_Abbr", county_fips_2022, question, number, wrong_in_county AND NOT has_official_count, is_cross_county_trade FROM judged WHERE county_fips_2022 IS NOT NULL
),
totals AS (
  SELECT parts.*, CASE WHEN parts.is_wrong THEN greatest((parts.number + 0.5) * exp(usual.usual_size - usual.size) - 0.5 - parts.number, 0) END AS missing
  FROM parts LEFT JOIN survey_usual_numbers usual ON usual.eavs_row_id = parts.eavs_row_id AND usual.question = parts.question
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
  coalesce(bool_or(regexp_like(totals.question, left_out.wrong_columns)), false)
    OR (totals.place_id <> totals."State_Abbr" AND count(*) = 1 AND count(*) FILTER (WHERE totals.is_wrong AND NOT totals.is_cross_county_trade) = 1) AS is_left_out
FROM totals
LEFT JOIN left_out ON left_out."Year" = totals."Year" AND left_out.place_id = totals.place_id
GROUP BY totals."Year", totals.place_id, totals.question, totals."State_Abbr"
