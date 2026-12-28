-- How completely each state's election offices answered the survey since 2020, with the questions that every survey
-- asked apart from newer ones. Taken together, new questions alone can make the answers seem to fall.
-- The survey has rows for "other" kinds, which most offices have nothing to put in. The file marks an empty one as
-- skipped in 2020 and leaves it blank from 2022 on, so here it counts as skipped in every year.
WITH asked AS (
  -- A survey asked a question when at least 100 offices gave a number or said that they have none.
  SELECT variable, "Year"
  FROM timeseries_missingness
  WHERE "Year" >= 2020
  GROUP BY variable, "Year"
  HAVING sum(reported) + sum(not_available) >= 100
), surveys AS (
  SELECT min("Year") AS first_year, count(DISTINCT "Year") AS n_surveys FROM asked
), grouped AS (
  SELECT variable,
         CASE WHEN count(*) = max(n_surveys) THEN 'every_survey' WHEN min("Year") > max(first_year) THEN 'newer' ELSE 'dropped' END AS question_group
  FROM asked CROSS JOIN surveys
  GROUP BY variable
), given AS (
  SELECT t."Year", t."State_Abbr", t."FIPSCode", make_array({each number in timeseries: t.$c}, {each number in timeseries_details: d.$c}) AS numbers
  FROM timeseries t
  JOIN timeseries_details d ON d.eavs_row_id = t.eavs_row_id
  WHERE t."Year" >= 2020
), pairs AS (
  -- Each office's codes next to the numbers it gave in each earlier survey. The lists are in the same order.
  SELECT c.eavs_row_id, c."Year", c."State_Abbr", unnest(make_array({each number in timeseries_codes: '$c'})) AS variable,
         unnest(make_array({each number in timeseries_codes: c.$c})) AS code, unnest(g.numbers) AS number_before
  FROM timeseries_codes c
  JOIN given g ON g."State_Abbr" = c."State_Abbr" AND g."FIPSCode" = c."FIPSCode" AND g."Year" < c."Year"
), stopped AS (
  -- "Not available" (-99, or -99999 in some files) where the office gave a number before.
  SELECT "Year", "State_Abbr", variable, count(*) FILTER (WHERE most > 0) AS after_number, count(*) FILTER (WHERE most = 0) AS after_zero
  FROM (
    SELECT eavs_row_id, "Year", "State_Abbr", variable, max(number_before) AS most
    FROM pairs WHERE code IN (-99, -99999) AND number_before >= 0
    GROUP BY eavs_row_id, "Year", "State_Abbr", variable
  ) found
  GROUP BY "Year", "State_Abbr", variable
), lost AS (
  -- An answer that the federal file lost counts as not asked, because the office may have given it.
  SELECT "Year", "State_Abbr", variable, count(*) AS n_lost FROM lost_answer_errors GROUP BY "Year", "State_Abbr", variable
), counted AS (
  SELECT m."Year", m."State_Abbr", g.question_group, count(*) AS questions, max(m.total_jurisdictions) AS jurisdictions,
         sum(m.total_jurisdictions) AS total_cells, sum(m.reported) AS reported, sum(m.not_available) AS not_available,
         sum(m.not_applicable) AS not_applicable, sum(m.valid_skip) AS valid_skip, sum(m.negative_anomaly) AS negative_anomaly,
         sum(m.not_asked + coalesce(l.n_lost, 0)) AS not_asked, sum(m.blank - coalesce(l.n_lost, 0)) AS blank,
         sum(CASE WHEN regexp_like(m.variable, '_oth[0-9]*$') THEN m.blank - coalesce(l.n_lost, 0) ELSE 0 END) AS blank_other,
         sum(coalesce(s.after_number, 0)) AS not_available_after_number, sum(coalesce(s.after_zero, 0)) AS not_available_after_zero
  FROM timeseries_missingness m
  JOIN asked a ON a.variable = m.variable AND a."Year" = m."Year"
  JOIN grouped g ON g.variable = m.variable
  LEFT JOIN lost l ON l."Year" = m."Year" AND l."State_Abbr" = m."State_Abbr" AND l.variable = m.variable
  LEFT JOIN stopped s ON s."Year" = m."Year" AND s."State_Abbr" = m."State_Abbr" AND s.variable = m.variable
  GROUP BY m."Year", m."State_Abbr", g.question_group
), totals AS (
  SELECT *, total_cells - not_asked - not_applicable - valid_skip - blank_other AS applicable_cells FROM counted
)
SELECT *,
       proportion(reported, applicable_cells) AS reported_of_applicable_share,
       proportion(not_available, applicable_cells) AS not_available_of_applicable_share,
       proportion(not_available_after_number, applicable_cells) AS not_available_after_number_share
FROM totals
WHERE applicable_cells > 0
