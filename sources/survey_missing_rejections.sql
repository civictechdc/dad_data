-- Offices that report 0 rejected mail ballots where many would be usual, so that the 0 most likely means no answer. One office
-- can have a good year. So each is held against its own other years and against its state that year, whichever expects fewer.
-- The ballots that came back can be wrong too. Where they are more than the office's usual number, grown or shrunk as usual in
-- the state that year, only that number counts. Where far fewer ballots were counted than came back, by more than a tenth and
-- 20, all that came back count: the ballots that weren't counted speak against the 0 themselves.
WITH ballots AS (
  SELECT rejected.eavs_row_id, rejected."State_Abbr", rejected."Year", rejected.office_code, rejected.number AS rejected, returned.number AS returned,
    coalesce(returned.number - counted.number > greatest(20, 0.1 * returned.number), false) AS far_fewer_counted
  FROM survey_unmarked_numbers rejected JOIN survey_unmarked_numbers returned ON returned.eavs_row_id = rejected.eavs_row_id AND returned.question = 'mail_ret'
  LEFT JOIN survey_numbers counted ON counted.eavs_row_id = rejected.eavs_row_id AND counted.question = 'mail_count'
  WHERE rejected.question = 'mail_rej_tot' AND returned.number > 0
),
states AS (
  SELECT "State_Abbr", "Year", sum(rejected) AS rejected, sum(rejected) / sum(returned) AS share FROM ballots GROUP BY "State_Abbr", "Year"
),
usual AS (
  SELECT ballots.eavs_row_id, median(CAST(other.rejected AS DOUBLE) / other.returned) AS share, median(CAST(other.returned AS DOUBLE)) AS returned
  FROM ballots JOIN ballots other ON other."State_Abbr" = ballots."State_Abbr" AND other.office_code = ballots.office_code AND other."Year" <> ballots."Year"
  GROUP BY ballots.eavs_row_id HAVING count(*) >= 3
),
growth AS (
  SELECT ballots."State_Abbr", ballots."Year", median(ballots.returned / usual.returned) AS growth
  FROM ballots JOIN usual ON usual.eavs_row_id = ballots.eavs_row_id GROUP BY ballots."State_Abbr", ballots."Year"
),
expected AS (
  SELECT ballots.*, CASE WHEN ballots.far_fewer_counted THEN ballots.returned ELSE least(ballots.returned, usual.returned * growth.growth) END
    * least(usual.share, states.share) AS expected
  FROM ballots JOIN usual ON usual.eavs_row_id = ballots.eavs_row_id JOIN states ON states."State_Abbr" = ballots."State_Abbr" AND states."Year" = ballots."Year"
  JOIN growth ON growth."State_Abbr" = ballots."State_Abbr" AND growth."Year" = ballots."Year"
),
marked AS (
  SELECT DISTINCT "State_Abbr", "Year" FROM survey_corrections WHERE level = 'state_total' AND regexp_like('mail_rej_tot', wrong_columns)
),
readings AS (
  SELECT 'office' AS level, eavs_row_id, "State_Abbr", "Year", split_part(eavs_row_id, '|', 4) AS office_name, 1 AS offices, expected
  FROM expected WHERE rejected = 0 AND expected >= 5
  UNION ALL
  -- Some small offices really reject none: with an average of 1, that happens to a third of them. Only what is missing beyond that counts.
  SELECT 'state', concat(CAST(expected."Year" AS VARCHAR), '|', expected."State_Abbr"), expected."State_Abbr", expected."Year", 'all', count(CASE WHEN expected.rejected = 0 THEN 1 END),
    sum(CASE WHEN expected.rejected = 0 THEN expected.expected ELSE 0 END) - sum(expected.expected * exp(-expected.expected))
  FROM expected JOIN states ON states."State_Abbr" = expected."State_Abbr" AND states."Year" = expected."Year"
  LEFT JOIN marked ON marked."State_Abbr" = expected."State_Abbr" AND marked."Year" = expected."Year"
  WHERE marked."Year" IS NULL
  GROUP BY expected."State_Abbr", expected."Year", states.rejected
  HAVING sum(CASE WHEN expected.rejected = 0 THEN expected.expected ELSE 0 END) - sum(expected.expected * exp(-expected.expected))
    >= greatest(50, 0.1 * (states.rejected + sum(CASE WHEN expected.rejected = 0 THEN expected.expected ELSE 0 END)))
)
SELECT readings.eavs_row_id, readings.level, readings."Year", readings."State_Abbr", readings.office_name, readings.offices, CAST(round(readings.expected) AS BIGINT) AS usually_rejected,
  -- From 5 a 0 is listed, from 10 it is judged.
  readings.expected >= 10 AS clearly_missing,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'no_mail_ballot_rejected' AND answer."State_Abbr" = readings."State_Abbr" AND answer.years = CAST(readings."Year" AS VARCHAR)
      AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM readings LEFT JOIN survey_place_codes code ON code.eavs_row_id = readings.eavs_row_id
