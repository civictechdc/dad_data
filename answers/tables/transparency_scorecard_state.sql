-- How completely each state's election offices answered the survey's 42 main questions since 2020.
-- An answer that the federal file lost counts as not asked, because the office may have given it.
WITH counted AS (
  SELECT "State_Abbr", "Year", count(DISTINCT variable) AS variables_evaluated, max(total_jurisdictions) AS jurisdictions,
         sum(total_jurisdictions) AS total_cells, sum(reported) AS reported, sum(not_available) AS not_available,
         sum(not_applicable) AS not_applicable, sum(valid_skip) AS valid_skip, sum(not_asked) AS not_asked,
         sum(negative_anomaly) AS negative_anomaly, sum(blank) AS blank
  FROM timeseries_missingness
  WHERE "Year" IN (2020, 2022, 2024) AND variable IN (SELECT variable FROM scorecard_questions)
  GROUP BY "State_Abbr", "Year"
), lost AS (
  SELECT "State_Abbr", "Year", count(*) AS n_lost
  FROM lost_answer_errors
  WHERE variable IN (SELECT variable FROM scorecard_questions)
  GROUP BY "State_Abbr", "Year"
), sorted AS (
  SELECT c.* REPLACE (c.not_asked + coalesce(l.n_lost, 0) AS not_asked, c.blank - coalesce(l.n_lost, 0) AS blank)
  FROM counted c
  LEFT JOIN lost l ON l."State_Abbr" = c."State_Abbr" AND l."Year" = c."Year"
), totals AS (
  SELECT *, total_cells - not_asked AS asked_cells, total_cells - not_asked - not_applicable - valid_skip AS applicable_cells
  FROM sorted
)
SELECT *,
       proportion(reported, asked_cells) AS reported_share,
       proportion(not_available, asked_cells) AS not_available_share,
       proportion(not_applicable, asked_cells) AS not_applicable_share,
       proportion(valid_skip, asked_cells) AS valid_skip_share,
       proportion(blank + negative_anomaly, asked_cells) AS blank_and_anomaly_share,
       proportion(reported, applicable_cells) AS reported_of_applicable_share,
       proportion(not_available, applicable_cells) AS not_available_of_applicable_share,
       proportion(blank + negative_anomaly, applicable_cells) AS blank_and_anomaly_of_applicable_share,
       completeness_tier(proportion(reported, applicable_cells)) AS completeness_tier
FROM totals
