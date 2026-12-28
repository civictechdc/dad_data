-- Counts that a state publishes itself for its counties or towns, next to the number that each gave to the federal survey.
WITH state_files AS (
  SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5) AS place_code, 'regist_tot' AS question, registered_voters AS state_number, 'al_voters_by_race' AS state_file, 'exact_canvass' AS comparison_grade FROM al_voters_by_race
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_tot', ballots_cast, 'al_turnout_by_race', 'exact_canvass' FROM al_turnout_by_race
  -- E-15 pre-SDR registration snapshot.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'regist_actv', registered_voters, 'ca_registration', 'snapshot_offset' FROM ca_registration
  -- Dec 1 snapshot (includes 16-17yo preregistrants from 2016+).
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'regist_tot', registered_voters, 'co_registration', 'snapshot_offset' FROM co_registration
  -- In 2010 and 2012 Colorado counted active voters on December 1, after many had changed.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'regist_actv', active_voters, 'co_registration', 'snapshot_offset' FROM co_registration WHERE "Year" >= 2014
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'regist_tot', registered_voters, 'id_turnout_county', 'same_vrs_export' FROM id_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_tot', ballots_cast, 'id_turnout_county', 'same_vrs_export' FROM id_turnout_county
  -- Shared VRS export: Indiana SoS and EAVS can carry the same county double-count error.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'regist_tot', registered_voters, 'in_turnout_county', 'same_vrs_export' FROM in_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_tot', ballots_cast, 'in_turnout_county', 'same_vrs_export' FROM in_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_ed', election_day_ballots, 'in_turnout_county', 'same_vrs_export' FROM in_turnout_county
  -- 2022/2024 counts overwritten dynamically by live voter list.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_tot', ballots_cast, 'md_turnout_county', 'snapshot_offset' FROM md_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_ed', election_day_ballots, 'md_turnout_county', 'snapshot_offset' FROM md_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_ev', early_ballots, 'md_turnout_county', 'snapshot_offset' FROM md_turnout_county
  -- 7 AM pre-SDR roll missing Election Day registrants.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'regist_tot', registered_voters, 'mn_voters_2006', 'snapshot_offset' FROM mn_voters_2006
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_tot', ballots_cast, 'mn_voters_2006', 'snapshot_offset' FROM mn_voters_2006
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_ed', election_day_ballots, 'mn_voters_2006', 'snapshot_offset' FROM mn_voters_2006
  -- Up to 2008 North Carolina's counties counted registered voters on another day than the state's file.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'regist_tot', registered_voters, 'nc_voter_statistics', 'same_vrs_export' FROM nc_voter_statistics WHERE "Year" >= 2010
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_tot', ballots_cast, 'nc_voter_statistics', 'same_vrs_export' FROM nc_voter_statistics
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_ed', election_day_ballots, 'nc_voter_statistics', 'same_vrs_export' FROM nc_voter_statistics
  -- From 2014 on the survey's early voters leave out those who voted from their car.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_ev', early_ballots, 'nc_voter_statistics', 'same_vrs_export' FROM nc_voter_statistics WHERE "Year" <= 2012
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_tot', ballots_cast, 'ne_turnout_county', 'exact_canvass' FROM ne_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_ed', election_day_ballots, 'ne_turnout_county', 'exact_canvass' FROM ne_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'regist_tot', registered_voters, 'nj_turnout_county', 'exact_canvass' FROM nj_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_tot', ballots_cast, 'nj_turnout_county', 'exact_canvass' FROM nj_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'regist_tot', registered_voters, 'tx_votes_county', 'same_vrs_export' FROM tx_votes_county
  -- Up to 2010 some counties gave Utah's book all registered voters and others only the active ones.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'regist_actv', registered_voters, 'ut_turnout_county', 'same_vrs_export' FROM ut_turnout_county WHERE "Year" >= 2012
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_tot', ballots_cast, 'ut_turnout_county', 'same_vrs_export' FROM ut_turnout_county
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'regist_actv', registered_voters, 'wa_ballot_reconciliation', 'exact_canvass'
  FROM wa_ballot_reconciliation WHERE election_type = 'General'
  -- In 2006 five counties still had polling places, and the state's file counts only ballots by mail.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, left(county_fips_2022, 5), 'turnout_tot', ballots_counted_total, 'wa_ballot_reconciliation', 'exact_canvass'
  FROM wa_ballot_reconciliation WHERE election_type = 'General' AND "Year" >= 2008
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, town_fips_2020, 'regist_actv', active_voters, 'ct_statement_of_vote', 'exact_canvass' FROM ct_statement_of_vote
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, town_fips_2020, 'turnout_tot', ballots_cast, 'ct_statement_of_vote', 'exact_canvass' FROM ct_statement_of_vote
  -- In 2012 the towns left ballots from abroad out of the survey's number, and in 2024 the book did.
  UNION ALL SELECT "State_Abbr", "Year", county_fips_2022, town_fips_2020, 'mail_count', mail_ballots_counted, 'ct_statement_of_vote', 'exact_canvass'
  FROM ct_statement_of_vote WHERE "Year" NOT IN (2012, 2024)
),
unmarked AS (
  SELECT eavs_row_id, question FROM survey_unmarked_numbers WHERE question IN ('regist_tot', 'regist_actv', 'turnout_tot', 'turnout_ed', 'turnout_ev', 'mail_count')
),
-- The state's own count of ballots that we use in place of the survey's number.
official AS (
  SELECT survey_row, max(official_ballots) AS ballots FROM survey_corrections WHERE official_ballots IS NOT NULL GROUP BY survey_row
),
compared AS (
  SELECT numbers.eavs_row_id, numbers.question, file."State_Abbr", file."Year", file.county_fips_2022, split_part(numbers.eavs_row_id, '|', 4) AS office_name,
    numbers.number AS survey_number, CAST(file.state_number AS DOUBLE) AS state_number, file.state_file, file.comparison_grade,
    numbers.number / file.state_number - 1 AS difference,
    unmarked.eavs_row_id IS NULL AS marked, CASE WHEN numbers.question = 'turnout_tot' THEN CAST(official.ballots AS DOUBLE) END AS official_number,
    EXISTS (
      SELECT 1 FROM survey_answers answer
      WHERE answer.rule = concat('state_files_fit.', numbers.question) AND answer."State_Abbr" = file."State_Abbr"
        AND answer.years = CAST(file."Year" AS VARCHAR) AND answer.place_id = file.place_code
    ) AS answered
  FROM state_files file
  JOIN survey_numbers numbers ON numbers.question = file.question
    AND split_part(numbers.eavs_row_id, '|', 1) = CAST(file."Year" AS VARCHAR) AND split_part(numbers.eavs_row_id, '|', 2) = file."State_Abbr"
    AND left(split_part(numbers.eavs_row_id, '|', 3), length(file.place_code)) = file.place_code
  LEFT JOIN official ON official.survey_row = regexp_replace(numbers.eavs_row_id, '[|][^|]*$', '')
  LEFT JOIN unmarked ON unmarked.eavs_row_id = numbers.eavs_row_id AND unmarked.question = numbers.question
  WHERE file.state_number > 0
),
-- Only the matched county and town counts reach this window. Exclude marked values from the reference.
offsets AS (
  SELECT compared.*, abs(survey_number - state_number) AS gap,
    median(CASE WHEN NOT marked THEN difference END) OVER peers AS usual_difference,
    count(CASE WHEN NOT marked THEN 1 END) OVER peers AS offices
  FROM compared
  WINDOW peers AS (PARTITION BY "State_Abbr", "Year", state_file, question)
)
SELECT eavs_row_id, question, "State_Abbr", "Year", county_fips_2022, office_name,
  survey_number, state_number, state_file, comparison_grade, difference,
  gap <= greatest(0.05 * state_number, 10)
    AND (comparison_grade <> 'exact_canvass' OR gap <= 1000
      -- A shared offset needs at least two peers. Round only to avoid floating error at two points.
      OR (offices >= 3 AND round(abs(difference - usual_difference), 12) <= 0.02)) AS fits,
  marked, official_number, answered
FROM offsets
