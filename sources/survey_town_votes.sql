-- Ballots that each New England town gave to the federal survey, next to the votes in the state's results.
WITH votes_by_race AS (
  SELECT 'RI' AS state, "Year" AS year, town_name AS place, 'turnout_tot' AS question, votes, 'ri_votes_by_town' AS votes_file FROM ri_votes_by_town
  UNION ALL SELECT 'RI', "Year", town_name, 'turnout_ed', election_day_votes, 'ri_votes_by_town' FROM ri_votes_by_town WHERE "Year" >= 2020
  UNION ALL SELECT 'RI', "Year", town_name, 'turnout_ev', early_votes, 'ri_votes_by_town' FROM ri_votes_by_town WHERE "Year" >= 2020
  UNION ALL SELECT 'RI', "Year", town_name, 'turnout_mail', mail_votes, 'ri_votes_by_town' FROM ri_votes_by_town WHERE "Year" >= 2020
  UNION ALL SELECT "State_Abbr", 2022, town_fips, 'turnout_tot', votes + coalesce(blank_votes, 0), 'town_votes_2022' FROM town_votes_2022
  UNION ALL SELECT "State_Abbr", 2024, left(jurisdiction_fips, 10), 'turnout_tot', sum(votes), 'medsl_2024_official_precinct'
  FROM medsl_2024_official_precinct WHERE "State_Abbr" IN ('ME', 'NH', 'VT') AND length(jurisdiction_fips) >= 10 GROUP BY 1, 3
),
votes AS (
  -- Everyone who votes in the race that drew most voters cast a ballot.
  SELECT state, year, place, question, votes_file, max(votes) AS votes FROM votes_by_race GROUP BY state, year, place, question, votes_file
),
offices AS (
  SELECT eavs_row_id, question, number AS ballots, CAST(split_part(eavs_row_id, '|', 1) AS BIGINT) AS year, split_part(eavs_row_id, '|', 2) AS state,
    split_part(eavs_row_id, '|', 4) AS office_name, left(split_part(eavs_row_id, '|', 3), 10) AS town_code
  FROM survey_numbers
  WHERE question IN ('turnout_tot', 'turnout_ed', 'turnout_ev', 'turnout_mail') AND split_part(eavs_row_id, '|', 2) IN ('MA', 'ME', 'NH', 'RI', 'VT')
),
pairs AS (
  SELECT offices.*, votes.votes, votes.votes_file, unmarked.eavs_row_id IS NULL AS marked
  FROM offices
  JOIN votes ON votes.state = offices.state AND votes.year = offices.year AND votes.question = offices.question
    AND votes.place = CASE offices.state WHEN 'RI' THEN regexp_replace(upper(offices.office_name), ' (TOWN|CITY)$', '') ELSE offices.town_code END
  LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = offices.eavs_row_id AND unmarked.question = offices.question
  WHERE votes.votes > 0
),
usual AS (
  -- Some voters skip the race, and some states leave their blank votes out. A ballot for each vote is the least there can be.
  SELECT state, year, question, greatest(median(ballots / votes), 1) AS usual_ratio FROM pairs GROUP BY state, year, question
)
SELECT pairs.eavs_row_id, pairs.question, pairs.state AS "State_Abbr", pairs.year AS "Year", pairs.office_name, pairs.ballots, pairs.votes, pairs.votes_file,
  usual.usual_ratio,
  CASE
    WHEN pairs.ballots < limits.low * pairs.votes AND pairs.votes - pairs.ballots > 10 THEN 'too few ballots'
    WHEN pairs.ballots > limits.high * usual.usual_ratio * pairs.votes AND pairs.ballots - usual.usual_ratio * pairs.votes > 10 THEN 'too many ballots'
    ELSE 'fits'
  END AS result,
  pairs.marked,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('town_votes_fit.', pairs.question) AND answer."State_Abbr" = pairs.state
      AND answer.years IN ('all', CAST(pairs.year AS VARCHAR)) AND answer.place_id = pairs.town_code
  ) AS answered
FROM pairs
JOIN usual ON usual.state = pairs.state AND usual.year = pairs.year AND usual.question = pairs.question
-- The ways of voting are only there to find two towns with each other's numbers. The state and the towns sort a few voters differently.
JOIN (VALUES (TRUE, 0.95, 1.05), (FALSE, 0.9, 1.1)) AS limits (all_ballots, low, high) ON limits.all_ballots = (pairs.question = 'turnout_tot')
