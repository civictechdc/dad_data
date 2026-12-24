-- Each pair is a count in the survey's 2004 to 2024 file and the same count in the year's own file.
WITH places AS (
  SELECT s.*, o.registered_voters AS original_registered_voters,
    o.active_voters AS original_active_voters,
    o.ballots AS original_ballots,
    o.removals AS original_removals,
    o.notices AS original_notices,
    o.mail_returned AS original_mail_returned,
    o.mail_counted AS original_mail_counted,
    o.provisional AS original_provisional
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
