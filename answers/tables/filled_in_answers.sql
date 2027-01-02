-- Answers that the survey's own form filled in with "not available" (-99), because another office gives the numbers, such
-- as Maui County for Kalawao County. Nobody left these out, so the scorecards count them as questions that don't apply.
WITH filled_in AS (
  SELECT state_abbr, places, '^(' || replace(replace(affected_columns, '*', '.*'), ';', '|') || ')$' AS questions,
         CAST(unnest(string_to_array(years, ';')) AS BIGINT) AS "Year"
  FROM upstream_errata
  WHERE array_has(string_to_array(marks, ';'), 'filled_in')
), offices AS (
  SELECT c.*, f.questions
  FROM filled_in f
  JOIN timeseries_codes c ON c."Year" = f."Year" AND c."State_Abbr" = f.state_abbr
   AND (f.places IS NULL OR array_has(string_to_array(f.places, ';'), c."FIPSCode"))
), names AS (
  SELECT make_array({each number in timeseries: '$c'}, {each number in timeseries_details: '$c'}, {each number in timeseries_other_answers: '$c'}) AS variables
), answers AS (
  SELECT o.eavs_row_id, o."Year", o."State_Abbr", o.questions, unnest(n.variables) AS variable,
         unnest(make_array({each number in timeseries: o.$c}, {each number in timeseries_details: o.$c}, {each number in timeseries_other_answers: o.$c})) AS code
  FROM offices o
  CROSS JOIN names n
)
SELECT DISTINCT eavs_row_id, "Year", "State_Abbr", variable
FROM answers
WHERE code = -99 AND regexp_like(variable, questions)
