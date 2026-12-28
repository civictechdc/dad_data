-- All ballots of a state in the survey, next to the state's own total.
-- Exempts legitimate zero-voter/zero-ballot unorganized townships (e.g. NH), compares states with >= 98% known-voter coverage,
-- and flags one-sided overcounts (survey_ballots > 1.02 * state_ballots) even when < 98% of offices report.
WITH offices AS (
  SELECT eavs_row_id,
         max(number) FILTER (WHERE question = 'regist_tot') AS regist_tot,
         max(number) FILTER (WHERE question = 'turnout_tot') AS raw_turnout_tot
  FROM survey_numbers
  WHERE question IN ('regist_tot', 'regist_actv', 'turnout_tot', 'turnout_ed')
  GROUP BY eavs_row_id
),
official AS (
  SELECT survey_row, max(official_ballots) AS ballots FROM survey_corrections WHERE official_ballots IS NOT NULL GROUP BY survey_row
),
-- A 0 stands for no answer unless the township explicitly has 0 registered voters and 0 ballots.
given AS (
  SELECT offices.eavs_row_id,
         CAST(split_part(offices.eavs_row_id, '|', 1) AS BIGINT) AS "Year",
         split_part(offices.eavs_row_id, '|', 2) AS "State_Abbr",
         CASE
           WHEN offices.regist_tot = 0 AND coalesce(offices.raw_turnout_tot, 0) = 0 THEN 0.0
           ELSE nullif(coalesce(CAST(official.ballots AS DOUBLE), unmarked.number), 0)
         END AS ballots,
         CASE
           WHEN offices.regist_tot = 0 AND coalesce(offices.raw_turnout_tot, 0) = 0 THEN 0.0
           ELSE coalesce(nullif(offices.regist_tot, 0), nullif(offices.raw_turnout_tot, 0))
         END AS weight
  FROM offices
  LEFT JOIN official ON official.survey_row = regexp_replace(offices.eavs_row_id, '[|][0-9]+$', '')
  LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = offices.eavs_row_id AND unmarked.question = 'turnout_tot'
),
states AS (
  SELECT "State_Abbr", "Year", count(*) AS offices,
         count(*) - count(ballots) AS without_number,
         coalesce(sum(ballots), 0.0) AS survey_ballots,
         coalesce(sum(weight) FILTER (WHERE ballots IS NOT NULL), 0.0) AS covered_weight,
         coalesce(sum(weight), 0.0) AS total_weight,
         bool_or(ballots IS NULL AND weight IS NULL) AS has_unweighted_missing
  FROM given GROUP BY "State_Abbr", "Year"
),
compared AS (
  SELECT states."State_Abbr", states."Year", states.offices, states.survey_ballots,
         CAST(uf_vep_turnout.total_ballots_counted AS DOUBLE) AS state_ballots,
         states.survey_ballots - uf_vep_turnout.total_ballots_counted AS difference,
         CASE
           WHEN states.without_number = 0 THEN 1.0
           WHEN states.has_unweighted_missing OR states.total_weight <= 0 THEN NULL
           ELSE states.covered_weight / states.total_weight
         END AS coverage_share,
         CASE
           WHEN states.without_number = 0 THEN 'full'
           WHEN NOT states.has_unweighted_missing AND states.total_weight > 0 AND states.covered_weight >= 0.98 * states.total_weight THEN 'partial_98pct'
           ELSE 'overcount_bound'
         END AS comparison_kind
  FROM states
  JOIN uf_vep_turnout ON uf_vep_turnout."State_Abbr" = states."State_Abbr" AND uf_vep_turnout."Year" = states."Year"
  -- New York filed 0 for every county in 2006. A whole state of zeros is no answer, and there is nothing to compare.
  WHERE uf_vep_turnout.total_ballots_counted > 0 AND states.survey_ballots > 0
    AND (states.without_number = 0
      OR (NOT states.has_unweighted_missing AND states.total_weight > 0 AND states.covered_weight >= 0.98 * states.total_weight)
      OR states.survey_ballots > 1.02 * uf_vep_turnout.total_ballots_counted)
)
SELECT "State_Abbr", "Year", offices, survey_ballots, state_ballots, difference,
  CASE comparison_kind
    WHEN 'full' THEN abs(difference) <= 0.02 * state_ballots
    WHEN 'partial_98pct' THEN survey_ballots <= 1.02 * state_ballots AND survey_ballots >= (coverage_share - 0.02) * state_ballots
    ELSE survey_ballots <= 1.02 * state_ballots
  END AS fits,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'states_add_up' AND answer."State_Abbr" = compared."State_Abbr" AND answer.years = CAST(compared."Year" AS VARCHAR)
  ) AS answered,
  coverage_share,
  comparison_kind
FROM compared
