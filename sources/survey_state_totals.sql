-- All ballots of a state in the survey, next to the state's own total. Only states where every office gave a number can be compared.
WITH offices AS (
  SELECT DISTINCT eavs_row_id FROM survey_numbers WHERE question IN ('regist_tot', 'regist_actv', 'turnout_tot', 'turnout_ed')
),
official AS (
  SELECT survey_row, max(official_ballots) AS ballots FROM survey_corrections WHERE official_ballots IS NOT NULL GROUP BY survey_row
),
-- A 0 stands for no answer here, since every office held the election.
given AS (
  SELECT offices.eavs_row_id, CAST(split_part(offices.eavs_row_id, '|', 1) AS BIGINT) AS "Year", split_part(offices.eavs_row_id, '|', 2) AS "State_Abbr",
    nullif(coalesce(CAST(official.ballots AS DOUBLE), unmarked.number), 0) AS ballots
  FROM offices
  LEFT JOIN official ON official.survey_row = regexp_replace(offices.eavs_row_id, '[|][0-9]+$', '')
  LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = offices.eavs_row_id AND unmarked.question = 'turnout_tot'
),
states AS (
  SELECT "State_Abbr", "Year", count(*) AS offices, count(*) - count(ballots) AS without_number, sum(ballots) AS survey_ballots FROM given GROUP BY "State_Abbr", "Year"
)
SELECT states."State_Abbr", states."Year", states.offices, states.survey_ballots, CAST(uf_vep_turnout.total_ballots_counted AS DOUBLE) AS state_ballots,
  states.survey_ballots - uf_vep_turnout.total_ballots_counted AS difference,
  abs(states.survey_ballots - uf_vep_turnout.total_ballots_counted) <= 0.02 * uf_vep_turnout.total_ballots_counted AS fits,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'states_add_up' AND answer."State_Abbr" = states."State_Abbr" AND answer.years = CAST(states."Year" AS VARCHAR)
  ) AS answered
FROM states JOIN uf_vep_turnout ON uf_vep_turnout."State_Abbr" = states."State_Abbr" AND uf_vep_turnout."Year" = states."Year"
WHERE states.without_number = 0 AND uf_vep_turnout.total_ballots_counted > 0
