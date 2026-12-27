-- Counts that a state publishes itself for its counties, next to the number that the county gave to the federal survey.
WITH state_files AS (
  SELECT "State_Abbr", "Year", county_fips_2022, 'regist_tot' AS question, registered_voters AS state_number, 'al_voters_by_race' AS state_file FROM al_voters_by_race
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, 'turnout_tot', ballots_cast, 'al_turnout_by_race' FROM al_turnout_by_race
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, 'regist_actv', registered_voters, 'ca_registration' FROM ca_registration
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, 'regist_tot', registered_voters, 'co_registration' FROM co_registration
  -- In 2010 and 2012 Colorado counted active voters on December 1, after many had changed.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, 'regist_actv', active_voters, 'co_registration' FROM co_registration WHERE "Year" >= 2014
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, 'regist_tot', registered_voters, 'nj_turnout_county' FROM nj_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, 'turnout_tot', ballots_cast, 'nj_turnout_county' FROM nj_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, 'regist_actv', registered_voters, 'wa_ballot_reconciliation'
  FROM wa_ballot_reconciliation WHERE election_type = 'General'
  -- In 2006 five counties still had polling places, and the state's file counts only ballots by mail.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, 'turnout_tot', ballots_counted_total, 'wa_ballot_reconciliation'
  FROM wa_ballot_reconciliation WHERE election_type = 'General' AND "Year" >= 2008
),
unmarked AS (
  SELECT eavs_row_id, question FROM survey_unmarked_numbers WHERE question IN ('regist_tot', 'regist_actv', 'turnout_tot')
)
SELECT numbers.eavs_row_id, numbers.question, file."State_Abbr", file."Year", file.county_fips_2022, split_part(numbers.eavs_row_id, '|', 4) AS office_name,
  numbers.number AS survey_number, CAST(file.state_number AS DOUBLE) AS state_number, file.state_file,
  numbers.number / file.state_number - 1 AS difference, abs(numbers.number / file.state_number - 1) <= 0.05 AS fits,
  unmarked.eavs_row_id IS NULL AS marked,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('state_files_fit.', numbers.question) AND answer."State_Abbr" = file."State_Abbr"
      AND answer.years = CAST(file."Year" AS VARCHAR) AND answer.place_id = file.county_fips_2022
  ) AS answered
FROM state_files file
JOIN survey_numbers numbers ON numbers.question = file.question
  AND split_part(numbers.eavs_row_id, '|', 1) = CAST(file."Year" AS VARCHAR) AND split_part(numbers.eavs_row_id, '|', 2) = file."State_Abbr"
  AND left(split_part(numbers.eavs_row_id, '|', 3), 5) = file.county_fips_2022
LEFT JOIN unmarked ON unmarked.eavs_row_id = numbers.eavs_row_id AND unmarked.question = numbers.question
WHERE file.state_number > 0
