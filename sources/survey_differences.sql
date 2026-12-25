-- Each pair is a count in our survey table and the same count in the year's own file. An empty count isn't
-- a 0: the two mean different things.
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
  SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'registered_voters' AS item, 'regist_tot' AS question, registered_voters AS survey_count, original_registered_voters AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'active_voters' AS item, 'regist_actv' AS question, regist_actv AS survey_count, original_active_voters AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'ballots' AS item, 'turnout_tot' AS question, ballots AS survey_count, original_ballots AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'removals' AS item, 'remov_tot' AS question, remov_tot AS survey_count, original_removals AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'notices' AS item, 'confnotc_tot' AS question, confnotc_tot AS survey_count, original_notices AS original_count FROM places
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'mail_returned' AS item, 'mail_ret' AS question, mail_ret AS survey_count, original_mail_returned AS original_count FROM places WHERE "Year" >= 2010
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'mail_counted' AS item, 'mail_count' AS question, mail_count AS survey_count, original_mail_counted AS original_count FROM places WHERE "Year" >= 2010
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'provisional' AS item, 'prov_tot' AS question, prov_tot AS survey_count, original_provisional AS original_count FROM places WHERE "Year" >= 2010
  -- The files of 2010 to 2018 name these questions in other ways, and so does 2020 for rejected mail ballots.
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'election_day' AS item, 'turnout_ed' AS question, turnout_ed AS survey_count, original_election_day AS original_count FROM places WHERE "Year" >= 2020 OR "Year" = 2006
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'early' AS item, 'turnout_ev' AS question, turnout_ev AS survey_count, original_early AS original_count FROM places WHERE "Year" >= 2020 OR "Year" = 2006
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'by_mail' AS item, 'turnout_mail' AS question, turnout_mail AS survey_count, original_by_mail AS original_count FROM places WHERE "Year" >= 2020 OR "Year" = 2006
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'removed_moved' AS item, 'remov_moved' AS question, remov_moved AS survey_count, original_removed_moved AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'removed_died' AS item, 'remov_death' AS question, remov_death AS survey_count, original_removed_died AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'removed_not_voting' AS item, 'remov_novote' AS question, remov_novote AS survey_count, original_removed_not_voting AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'notices_unanswered' AS item, 'confnotc_unret' AS question, confnotc_unret AS survey_count, original_notices_unanswered AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'mail_sent' AS item, 'mail_trans_tot' AS question, mail_trans_tot AS survey_count, original_mail_sent AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'mail_rejected' AS item, 'mail_rej_tot' AS question, mail_rej_tot AS survey_count, original_mail_rejected AS original_count FROM places WHERE "Year" >= 2022
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'poll_workers' AS item, 'pworker_tot' AS question, pworker_tot AS survey_count, original_poll_workers AS original_count FROM places WHERE "Year" >= 2020 OR "Year" = 2006
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'polling_places' AS item, 'pollplace_ed_tot' AS question, pollplace_ed_tot AS survey_count, original_polling_places AS original_count FROM places WHERE "Year" >= 2020
  UNION ALL SELECT eavs_row_id, "Year", "State_Abbr", office_name, 'precincts' AS item, 'precinct_tot' AS question, precinct_tot AS survey_count, original_precincts AS original_count FROM places WHERE "Year" >= 2020
)
SELECT p.eavs_row_id, p.item, p."Year", p."State_Abbr", p.office_name,
  CAST(p.survey_count AS DOUBLE) AS survey_count, CAST(p.original_count AS DOUBLE) AS original_count,
  -- Both federal files have a number that isn't this office's, and the list of changes says so.
  EXISTS (
    SELECT 1 FROM survey_changed_values changed
    WHERE changed.eavs_row_id = p.eavs_row_id AND changed.question = p.question
      AND changed.filed_number IS NOT DISTINCT FROM CAST(p.original_count AS DOUBLE)
  ) AS we_changed_it,
  EXISTS (
    SELECT 1 FROM survey_answers a
    WHERE a.rule IN ('same_as_original', concat('same_as_original.', p.item)) AND a."State_Abbr" = p."State_Abbr"
      AND a.place_id IN ('all', code.place_id) AND a.years = CAST(p."Year" AS VARCHAR)
  ) AS answered
FROM pairs p
LEFT JOIN survey_place_codes code ON code.eavs_row_id = p.eavs_row_id
WHERE CAST(p.survey_count AS DOUBLE) IS DISTINCT FROM CAST(p.original_count AS DOUBLE)
