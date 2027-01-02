-- How completely each state's election offices answered the survey since 2020, with the questions that every survey
-- asked apart from newer ones. Taken together, new questions alone can make the answers seem to fall. Each row is for
-- the questions that the same surveys asked (`asked_in`), so a group never gains or loses one from year to year.
-- The survey has rows for "other" kinds, which most offices have nothing to put in. The file marks an empty one as
-- skipped in 2020 and leaves it blank from 2022 on, so here it counts as skipped in every year.
-- An answer that the survey's own form filled in (`filled_in`) counts as a question that doesn't apply.
WITH asked AS (
  -- A survey asked a question when at least 100 offices gave a number or said that they have none.
  SELECT variable, "Year"
  FROM survey_missing_answers
  WHERE "Year" >= 2020
  GROUP BY variable, "Year"
  HAVING sum(reported) + sum(not_available) >= 100
), surveys AS (
  -- How many surveys there have been from each one on.
  SELECT "Year", count(*) OVER (ORDER BY "Year" DESC) AS n_since, count(*) OVER () AS n_surveys
  FROM (SELECT DISTINCT "Year" FROM asked) years
), grouped AS (
  SELECT a.variable, string_agg(CAST(a."Year" AS VARCHAR), ', ' ORDER BY a."Year") AS asked_in,
         CASE WHEN count(*) < max(s.n_since) THEN 'dropped' WHEN count(*) = max(s.n_surveys) THEN 'every_survey' ELSE 'newer' END AS question_group
  FROM asked a
  JOIN surveys s ON s."Year" = a."Year"
  GROUP BY a.variable
), given AS (
  SELECT t."Year", t."State_Abbr", t."FIPSCode",
         make_array({each number in timeseries: t.$c}, {each number in timeseries_details: d.$c}, {each number in timeseries_other_answers: o.$c}) AS numbers
  FROM timeseries t
  JOIN timeseries_details d ON d.eavs_row_id = t.eavs_row_id
  JOIN timeseries_other_answers o ON o.eavs_row_id = t.eavs_row_id
  WHERE t."Year" >= 2020
), names AS (
  SELECT make_array({each number in timeseries: '$c'}, {each number in timeseries_details: '$c'}, {each number in timeseries_other_answers: '$c'}) AS variables
), pairs AS (
  -- Each office's codes next to the numbers it gave in each earlier survey. The lists are in the same order.
  SELECT c.eavs_row_id, c."Year", c."State_Abbr", unnest(n.variables) AS variable,
         unnest(make_array({each number in timeseries: c.$c}, {each number in timeseries_details: c.$c}, {each number in timeseries_other_answers: c.$c})) AS code, unnest(g.numbers) AS number_before
  FROM timeseries_codes c
  JOIN given g ON g."State_Abbr" = c."State_Abbr" AND g."FIPSCode" = c."FIPSCode" AND g."Year" < c."Year"
  CROSS JOIN names n
), listed AS (
  SELECT unnest(variables) AS variable FROM names
), stopped AS (
  -- "Not available" (-99, or -99999 in some files) where the office gave a number before.
  SELECT "Year", "State_Abbr", variable, count(*) FILTER (WHERE most > 0) AS after_number, count(*) FILTER (WHERE most = 0) AS after_zero
  FROM (
    SELECT p.eavs_row_id, p."Year", p."State_Abbr", p.variable, max(p.number_before) AS most
    FROM pairs p
    LEFT JOIN filled_in_answers f ON f.eavs_row_id = p.eavs_row_id AND f.variable = p.variable
    WHERE p.code IN (-99, -99999) AND p.number_before >= 0 AND f.variable IS NULL
    GROUP BY p.eavs_row_id, p."Year", p."State_Abbr", p.variable
  ) found
  GROUP BY "Year", "State_Abbr", variable
), lost AS (
  -- An answer that the federal file lost counts as not asked, because the office may have given it.
  SELECT "Year", "State_Abbr", variable, count(*) AS n_lost FROM lost_answer_errors GROUP BY "Year", "State_Abbr", variable
), filled AS (
  SELECT "Year", "State_Abbr", variable, count(*) AS filled_in FROM filled_in_answers GROUP BY "Year", "State_Abbr", variable
), cells AS (
  -- The answers of one state to one question. The scorecards count only the survey's main questions.
  SELECT m."Year", m."State_Abbr", g.asked_in, g.question_group, q.variable IS NOT NULL AS is_main, m.total_jurisdictions, m.reported,
         m.not_available - coalesce(f.filled_in, 0) AS not_available, m.not_applicable + coalesce(f.filled_in, 0) AS not_applicable,
         coalesce(f.filled_in, 0) AS filled_in, m.valid_skip, m.negative_anomaly, m.not_asked + coalesce(l.n_lost, 0) AS not_asked, m.blank - coalesce(l.n_lost, 0) AS blank,
         CASE WHEN regexp_like(m.variable, '_oth[0-9]*$') THEN m.blank - coalesce(l.n_lost, 0) ELSE 0 END AS blank_other,
         CASE WHEN k.variable IS NOT NULL THEN coalesce(s.after_number, 0) END AS after_number,
         CASE WHEN k.variable IS NOT NULL THEN coalesce(s.after_zero, 0) END AS after_zero
  FROM survey_missing_answers m
  JOIN asked a ON a.variable = m.variable AND a."Year" = m."Year"
  JOIN grouped g ON g.variable = m.variable
  LEFT JOIN scorecard_questions q ON q.variable = m.variable
  LEFT JOIN listed k ON k.variable = m.variable
  LEFT JOIN lost l ON l."Year" = m."Year" AND l."State_Abbr" = m."State_Abbr" AND l.variable = m.variable
  LEFT JOIN filled f ON f."Year" = m."Year" AND f."State_Abbr" = m."State_Abbr" AND f.variable = m.variable
  LEFT JOIN stopped s ON s."Year" = m."Year" AND s."State_Abbr" = m."State_Abbr" AND s.variable = m.variable
), counted AS (
  SELECT *, total_jurisdictions - not_asked - not_applicable - valid_skip - blank_other AS applicable FROM cells
), totals AS (
  SELECT "Year", "State_Abbr", asked_in, question_group, count(*) AS questions, max(total_jurisdictions) AS jurisdictions,
         sum(total_jurisdictions) AS total_cells, sum(reported) AS reported, sum(not_available) AS not_available,
         sum(not_applicable) AS not_applicable, sum(valid_skip) AS valid_skip, sum(not_asked) AS not_asked,
         sum(negative_anomaly) AS negative_anomaly, sum(blank) AS blank, sum(blank_other) AS blank_other, sum(filled_in) AS filled_in, sum(applicable) AS applicable_cells,
         -- Nobody can tell who stopped answering a question that `sources.json` doesn't list. An empty number stops the
         -- build, where a 0 would say that nobody did. Add the question to `timeseries_other_answers`.
         CASE WHEN count(after_number) = count(*) THEN sum(after_number) END AS not_available_after_number,
         CASE WHEN count(after_zero) = count(*) THEN sum(after_zero) END AS not_available_after_zero,
         count(*) FILTER (WHERE is_main) AS main_questions, sum(CASE WHEN is_main THEN applicable ELSE 0 END) AS main_applicable_cells,
         sum(CASE WHEN is_main THEN reported ELSE 0 END) AS main_reported
  FROM counted
  GROUP BY "Year", "State_Abbr", asked_in, question_group
)
SELECT *,
       proportion(reported, applicable_cells) AS reported_of_applicable_share,
       proportion(not_available, applicable_cells) AS not_available_of_applicable_share,
       proportion(not_available_after_number, applicable_cells) AS not_available_after_number_share,
       proportion(main_reported, main_applicable_cells) AS main_reported_of_applicable_share
FROM totals
WHERE applicable_cells > 0
