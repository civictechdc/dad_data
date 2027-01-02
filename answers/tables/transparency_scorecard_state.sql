-- How completely each state's election offices answered the survey's 42 main questions since 2020.
-- An answer that the federal file lost counts as not asked, because the office may have given it.
-- An empty row for "other" kinds isn't a missing answer: most offices have nothing to put in it. The file marks it as
-- skipped in 2020 and leaves it blank from 2022 on. `blank_other` counts those rows.
-- An answer that the survey's own form filled in (`filled_in`) counts as a question that doesn't apply.
WITH lost AS (
  SELECT "State_Abbr", "Year", variable, count(*) AS n_lost
  FROM lost_answer_errors
  GROUP BY "State_Abbr", "Year", variable
), filled AS (
  SELECT "State_Abbr", "Year", variable, count(*) AS filled_in
  FROM filled_in_answers
  GROUP BY "State_Abbr", "Year", variable
), cells AS (
  SELECT m.* REPLACE (m.not_asked + coalesce(l.n_lost, 0) AS not_asked, m.blank - coalesce(l.n_lost, 0) AS blank,
                      m.not_available - coalesce(f.filled_in, 0) AS not_available, m.not_applicable + coalesce(f.filled_in, 0) AS not_applicable),
         coalesce(f.filled_in, 0) AS filled_in,
         CASE WHEN m.variable = 'prov_oth' THEN m.blank - coalesce(l.n_lost, 0) ELSE 0 END AS blank_other
  FROM survey_missing_answers m
  LEFT JOIN lost l ON l."State_Abbr" = m."State_Abbr" AND l."Year" = m."Year" AND l.variable = m.variable
  LEFT JOIN filled f ON f."State_Abbr" = m."State_Abbr" AND f."Year" = m."Year" AND f.variable = m.variable
  WHERE m."Year" IN (2020, 2022, 2024) AND m.variable IN (SELECT variable FROM scorecard_questions)
), counted AS (
  SELECT "State_Abbr", "Year", count(DISTINCT variable) AS variables_evaluated, max(total_jurisdictions) AS jurisdictions,
         sum(total_jurisdictions) AS total_cells, sum(reported) AS reported, sum(not_available) AS not_available,
         sum(not_applicable) AS not_applicable, sum(valid_skip) AS valid_skip, sum(not_asked) AS not_asked,
         sum(negative_anomaly) AS negative_anomaly, sum(blank) AS blank, sum(blank_other) AS blank_other,
         sum(filled_in) AS filled_in
  FROM cells
  GROUP BY "State_Abbr", "Year"
), totals AS (
  SELECT *, total_cells - not_asked AS asked_cells,
         total_cells - not_asked - not_applicable - valid_skip - blank_other AS applicable_cells
  FROM counted
)
SELECT *,
       proportion(reported, asked_cells) AS reported_share,
       proportion(not_available, asked_cells) AS not_available_share,
       proportion(not_applicable, asked_cells) AS not_applicable_share,
       proportion(valid_skip, asked_cells) AS valid_skip_share,
       proportion(blank + negative_anomaly, asked_cells) AS blank_and_anomaly_share,
       proportion(reported, applicable_cells) AS reported_of_applicable_share,
       proportion(not_available, applicable_cells) AS not_available_of_applicable_share,
       proportion(blank - blank_other + negative_anomaly, applicable_cells) AS blank_and_anomaly_of_applicable_share,
       completeness_tier(proportion(reported, applicable_cells)) AS completeness_tier
FROM totals
