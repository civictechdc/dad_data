-- Answers of one office that can't all be right. Each reading compares counts that a typing mistake,
-- or a 0 in place of "no answer", sets apart.
WITH counts AS (
  SELECT *,
    coalesce(turnout_ed, 0) + coalesce(turnout_ev, 0) + coalesce(turnout_mail, 0) + coalesce(turnout_allmail, 0)
      + coalesce(turnout_uocava, 0) + coalesce(turnout_prov, 0) AS ways_of_voting,
    turnout_ed IS NOT NULL AND turnout_ev IS NOT NULL AND turnout_mail IS NOT NULL AS gave_each_way
  FROM survey_counts
),
wrong AS (
  SELECT survey_row, string_agg(wrong_columns, '|') AS wrong_columns FROM survey_corrections
  WHERE level = 'row' GROUP BY survey_row
),
readings AS (
  -- Before 2008 the survey had no question for each way of voting.
  SELECT eavs_row_id, 'ways_of_voting' AS reading,
    ways_of_voting AS number, ballots AS other_number
  FROM counts
  WHERE "Year" >= 2008 AND ballots > 1000
    AND ((gave_each_way AND 10 * ways_of_voting < 8 * ballots) OR (turnout_ed IS NOT NULL AND 4 * ways_of_voting < ballots))
  UNION ALL
  SELECT eavs_row_id, 'mail_voters', turnout_mail, mail_count
  FROM counts
  WHERE ballots > 0 AND "Year" >= 2008 AND mail_count >= 20 AND 10 * turnout_mail < mail_count AND 2 * coalesce(turnout_allmail, 0) < mail_count
    -- Some offices count their voters by mail as early voters.
    AND 10 * abs(turnout_mail + coalesce(turnout_ev, 0) - mail_count) > mail_count
  UNION ALL
  SELECT eavs_row_id, 'mail_counted', mail_count, mail_ret
  FROM counts
  -- What came back is counted or rejected. Voters by mail can't tell: some states work them out from the ballots counted.
  WHERE (mail_ret >= 20 AND 2 * (mail_count + coalesce(mail_rej_tot, 0)) < mail_ret)
    OR (mail_ret > 500 AND turnout_mail > 500 AND 2 * mail_count < turnout_mail AND 2 * mail_count < mail_ret)
  UNION ALL
  SELECT eavs_row_id, 'active_voters', regist_actv + coalesce(regist_inctv, 0), registered_voters
  FROM counts
  WHERE registered_voters > 1000 AND 10 * (regist_actv + coalesce(regist_inctv, registered_voters / 2)) < 7 * registered_voters
  UNION ALL
  SELECT eavs_row_id, 'removals', coalesce(remov_moved, 0) + coalesce(remov_death, 0) + coalesce(remov_convic, 0) + coalesce(remov_novote, 0), remov_tot
  FROM counts
  WHERE remov_tot = 0 AND coalesce(remov_moved, 0) + coalesce(remov_death, 0) + coalesce(remov_convic, 0) + coalesce(remov_novote, 0) > 0
  UNION ALL
  SELECT eavs_row_id, 'mail_ballots', mail_ret, ballots
  FROM counts
  WHERE 100 * mail_ret > 105 * ballots + 10000
  UNION ALL
  SELECT eavs_row_id, 'inactive_voters', regist_inctv, registered_voters
  FROM counts
  WHERE registered_voters >= 500 AND 10 * regist_inctv > 6 * registered_voters
  UNION ALL
  -- More places for one way of voting than in all, or a total that the places for Election Day and early voting leave far behind.
  -- These counts are small, so the limits are low.
  SELECT eavs_row_id, 'polling_places', greatest(pollplace_ed_tot, coalesce(pollplace_ev_tot, 0)), pollplace_tot
  FROM counts
  WHERE pollplace_ed_tot > 0 AND ((pollplace_tot > 0 AND 10 * greatest(pollplace_ed_tot, coalesce(pollplace_ev_tot, 0)) >= 13 * pollplace_tot + 20)
    OR ("Year" >= 2008 AND pollplace_tot > 3 * (pollplace_ed_tot + coalesce(pollplace_ev_tot, 0))))
  UNION ALL
  SELECT eavs_row_id, 'drop_boxes', greatest(coalesce(dropbox_ed_tot, 0), coalesce(dropbox_ev_tot, 0)), dropbox_tot
  FROM counts
  WHERE dropbox_tot >= 0 AND greatest(coalesce(dropbox_ed_tot, 0), coalesce(dropbox_ev_tot, 0)) > dropbox_tot
  UNION ALL
  -- Many offices write to every voter, and some more than once. So a number above the registered voters
  -- is only wrong where the total that it belongs to is wrong as well.
  SELECT counts.eavs_row_id, 'notices', greatest(coalesce(confnotc_unret, 0), coalesce(confnotc_nochange, 0)), registered_voters
  FROM counts
  JOIN wrong ON wrong.survey_row = regexp_replace(counts.eavs_row_id, '[|][0-9]+$', '') AND regexp_like('confnotc_tot', wrong.wrong_columns)
  WHERE greatest(coalesce(confnotc_unret, 0), coalesce(confnotc_nochange, 0)) > registered_voters
)
SELECT
  readings.eavs_row_id,
  readings.reading,
  counts."Year",
  counts."State_Abbr",
  counts.office_name,
  readings.number,
  readings.other_number,
  coalesce(
    CASE readings.reading
      WHEN 'ways_of_voting' THEN regexp_like('turnout_ed', wrong.wrong_columns) OR regexp_like('turnout_ev', wrong.wrong_columns)
        OR regexp_like('turnout_mail', wrong.wrong_columns) OR regexp_like('turnout_tot', wrong.wrong_columns)
      WHEN 'mail_voters' THEN regexp_like('turnout_mail', wrong.wrong_columns) OR regexp_like('mail_count', wrong.wrong_columns)
      WHEN 'mail_counted' THEN regexp_like('mail_count', wrong.wrong_columns) OR regexp_like('mail_ret', wrong.wrong_columns)
      WHEN 'active_voters' THEN regexp_like('regist_actv', wrong.wrong_columns) OR regexp_like('regist_tot', wrong.wrong_columns)
      WHEN 'mail_ballots' THEN regexp_like('mail_ret', wrong.wrong_columns) OR regexp_like('turnout_tot', wrong.wrong_columns)
      WHEN 'removals' THEN regexp_like('remov_tot', wrong.wrong_columns)
      WHEN 'polling_places' THEN regexp_like('pollplace_ed_tot', wrong.wrong_columns) OR regexp_like('pollplace_tot', wrong.wrong_columns)
        OR regexp_like('pollplace_ev_tot', wrong.wrong_columns)
      WHEN 'drop_boxes' THEN regexp_like('dropbox_ed_tot', wrong.wrong_columns) OR regexp_like('dropbox_tot', wrong.wrong_columns)
        OR regexp_like('dropbox_ev_tot', wrong.wrong_columns)
      WHEN 'inactive_voters' THEN regexp_like('regist_inctv', wrong.wrong_columns) OR regexp_like('regist_tot', wrong.wrong_columns)
      ELSE regexp_like('confnotc_unret', wrong.wrong_columns) OR regexp_like('confnotc_nochange', wrong.wrong_columns)
        OR regexp_like('regist_tot', wrong.wrong_columns)
    END, false
  ) OR EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'answers_agree.' || readings.reading AND answer."State_Abbr" = counts."State_Abbr"
      AND answer.years = CAST(counts."Year" AS VARCHAR) AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM readings
JOIN survey_counts counts ON counts.eavs_row_id = readings.eavs_row_id
LEFT JOIN survey_place_codes code ON code.eavs_row_id = readings.eavs_row_id
LEFT JOIN wrong ON wrong.survey_row = regexp_replace(readings.eavs_row_id, '[|][0-9]+$', '')
