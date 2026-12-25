-- Each pair is a count in the survey's 2004 to 2024 file and the same count in the year's own file.
WITH places AS (
  SELECT s.*, o.registered_voters AS original_registered_voters,
    o.active_voters AS original_active_voters,
    o.ballots AS original_ballots,
    o.removals AS original_removals,
    o.notices AS original_notices,
    o.mail_returned AS original_mail_returned,
    o.mail_counted AS original_mail_counted,
    o.provisional AS original_provisional,
    o.election_day AS original_election_day,
    o.early AS original_early,
    o.by_mail AS original_by_mail,
    o.removed_moved AS original_removed_moved,
    o.removed_died AS original_removed_died,
    o.removed_not_voting AS original_removed_not_voting,
    o.notices_unanswered AS original_notices_unanswered,
    o.mail_sent AS original_mail_sent,
    o.mail_rejected AS original_mail_rejected,
    o.poll_workers AS original_poll_workers,
    o.polling_places AS original_polling_places,
    o.precincts AS original_precincts
  FROM survey_counts s
  -- Wisconsin's codes have five digits in one file and ten in the other.
  JOIN survey_originals o ON o."Year" = s."Year" AND o.survey_code = lpad(split_part(s.eavs_row_id, '|', 3), 10, '0')
),
pairs AS (
  SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'registered_voters' AS item, registered_voters AS survey_count, original_registered_voters AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'active_voters' AS item, regist_actv AS survey_count, original_active_voters AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'ballots' AS item, ballots AS survey_count, original_ballots AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'removals' AS item, remov_tot AS survey_count, original_removals AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'notices' AS item, confnotc_tot AS survey_count, original_notices AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'mail_returned' AS item, mail_ret AS survey_count, original_mail_returned AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'mail_counted' AS item, mail_count AS survey_count, original_mail_counted AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'provisional' AS item, prov_tot AS survey_count, original_provisional AS original_count FROM places
  -- The files of 2010 to 2018 name these questions in other ways, and so does 2020 for rejected mail ballots.
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'election_day' AS item, turnout_ed AS survey_count, original_election_day AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'early' AS item, turnout_ev AS survey_count, original_early AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'by_mail' AS item, turnout_mail AS survey_count, original_by_mail AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'removed_moved' AS item, remov_moved AS survey_count, original_removed_moved AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'removed_died' AS item, remov_death AS survey_count, original_removed_died AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'removed_not_voting' AS item, remov_novote AS survey_count, original_removed_not_voting AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'notices_unanswered' AS item, confnotc_unret AS survey_count, original_notices_unanswered AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'mail_sent' AS item, mail_trans_tot AS survey_count, original_mail_sent AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'mail_rejected' AS item, mail_rej_tot AS survey_count, original_mail_rejected AS original_count FROM places WHERE "Year" >= 2022
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'poll_workers' AS item, pworker_tot AS survey_count, original_poll_workers AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'polling_places' AS item, pollplace_ed_tot AS survey_count, original_polling_places AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'precincts' AS item, precinct_tot AS survey_count, original_precincts AS original_count FROM places WHERE "Year" >= 2020
)
SELECT p.eavs_row_id, p.item, p."Year", p."State_Abbr", p.office_name,
  coalesce(CAST(p.survey_count AS DOUBLE), 0) AS survey_count,
  coalesce(CAST(p.original_count AS DOUBLE), 0) AS original_count,
  EXISTS (
    SELECT 1 FROM survey_answers a
    WHERE a.rule = 'same_as_original' AND a."State_Abbr" = p."State_Abbr" AND a.place_id IN ('all', code.place_id)
      AND a.years = CAST(p."Year" AS VARCHAR)
  ) AS answered
FROM pairs p
LEFT JOIN survey_place_codes code ON code.eavs_row_id = p.eavs_row_id
WHERE coalesce(CAST(p.survey_count AS DOUBLE), 0) <> coalesce(CAST(p.original_count AS DOUBLE), 0)
