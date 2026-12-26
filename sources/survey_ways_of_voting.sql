-- One row for each office in one year, with its voters by way of voting. Numbers that are marked as wrong are empty.
SELECT eavs_row_id, "Year", "State_Abbr", office_code, max(CASE WHEN question = 'turnout_tot' THEN number END) AS ballots,
  max(CASE WHEN question = 'turnout_ed' THEN number END) AS election_day, max(CASE WHEN question = 'turnout_ev' THEN number END) AS early,
  max(CASE WHEN question = 'turnout_mail' THEN number END) AS by_mail, max(CASE WHEN question = 'turnout_allmail' THEN number END) AS all_mail,
  sum(CASE WHEN question <> 'turnout_tot' THEN number ELSE 0 END) AS added
FROM survey_unmarked_numbers
WHERE question IN ('turnout_tot', 'turnout_ed', 'turnout_ev', 'turnout_mail', 'turnout_allmail', 'turnout_uocava', 'turnout_prov', 'turnout_oth')
GROUP BY eavs_row_id, "Year", "State_Abbr", office_code
